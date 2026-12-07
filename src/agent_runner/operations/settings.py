"""Workgroup settings of the formal checks (03-api.md sections 9 and 10, `settings.workgroup`; 05-runner.md section 12
step 3).

The inbox hands every verified `settings.workgroup` event (E1-E5, author `wg:write` at `lh`, decrypted with a held
scope key) to `keep`: the body must be exactly `{repositories, protected_branches, pr_draft_default}` with the contract
shapes, optionally with `merge_criteria` and `separate_duties` (KOR-51, ADR-094 sections 5 and 6) and
`unsigned_commits` (FIX-03: whether `github.commit` may leave a commit unsigned on request; default false) and
`fixed_tasks` (CI-04: the fixed task of a repository, spec 16 sections 17.3 and 17.9; default none), else the event is
refused (`settings_invalid`). The latest event per workgroup wins by its signed header (`ts`, then the
event ID), never by the hub's scope order (`scope_seq`) or the arrival order, so an older event served again never
replaces a newer one (ADR-039); it is kept as received with the author's verified signing key
(`runner.workgroup_settings`) and opened again only into memory (`load`). The signed `ts` is read from the stored
header, so a row kept before this rule needs no migration. Such a row holds the event at the highest scope position;
when that event was signed before another one the device had already handled (a writer whose clock was behind), the
row keeps it, while the web client and the tool show the later-signed one, until an event signed after the row's
arrives - which every writer's next save is, since it signs after the latest signed event of the scope.

The signed `ts` counts only within the request window of the hub (`TIME_WINDOW_S`, 120 seconds): an event signed more
than that after the hub received it (`received_at`) is refused (`time_skew`, `signed_in_time`), so no event wins by a
time ahead of the clocks; the web client and the tool leave such an event out as well. A row kept before this rule
whose `ts` is more than the window ahead of the database clock gives way to the next event, whatever its signed time.

Without any verified event a workgroup has the defaults: no repository list, no protected branch (ADR-079 section 3,
A17: GitHub's own branch protection applies; a workgroup may set its own list), pull requests as drafts.

The repository list is an optional restriction (KOR-30, ADR-054): an empty list (no event, or an event with
`repositories: []`) allows every repository the acting user's GitHub connection reaches - GitHub itself is the boundary
(`repo_not_accessible` in the pre-checks); a non-empty list allows exactly its repositories. A stored event that no
longer opens or parses may have held a list, so it fails closed: `UNREADABLE` allows no repository until a new event
is saved.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.operations.rules import DEFAULT_PROTECTED
from agent_runner.operations.stored import open_stored
from agent_runner.sync.http import TIME_WINDOW_S

INVALID = "settings_invalid"
TIME_SKEW = "time_skew"
KEYS = frozenset({"repositories", "protected_branches", "pr_draft_default"})
OPTIONAL_KEYS = frozenset({"merge_criteria", "separate_duties", "unsigned_commits", "fixed_tasks"})
CRITERIA_KEYS = frozenset({"passed_verdicts", "verdict_profile", "checks_green", "github_approvals"})
_PROFILE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
MAX_REPOSITORIES = 500
MAX_PATTERNS = 100
_REPO_RE = re.compile(r"^[a-z0-9-]{1,39}/[a-z0-9._-]{1,100}$")
_PATTERN_RE = re.compile(r"^[A-Za-z0-9._/*+-]{1,200}$")


class SettingsInvalid(ValueError):
    """A `settings.workgroup` body that does not have the contract shape."""


@dataclass(frozen=True)
class MergeCriteria:
    """The formal criteria of `github.merge` (ADR-094 section 5); the defaults require nothing."""

    passed_verdicts: int = 0
    verdict_profile: str = "review"
    checks_green: bool = False
    github_approvals: int = 0


@dataclass(frozen=True)
class WorkgroupSettings:
    repositories: frozenset[str]
    """Allowed repositories, lower case; empty means no restriction."""
    protected_branches: tuple[str, ...]
    pr_draft_default: bool
    merge_criteria: MergeCriteria = MergeCriteria()
    separate_duties: bool = False
    unsigned_commits: bool = False
    """A commit may be left unsigned when the request asks `signing:"none"` (FIX-03); default: every commit signed."""
    fixed_tasks: frozenset[tuple[str, str]] = frozenset()
    """`(repository, task ID)` of each repository's fixed task (CI-04); empty: none."""
    unreadable: bool = False
    """The stored event no longer opens or parses: no repository is allowed (fail closed)."""

    @property
    def restricted(self) -> bool:
        """True when the workgroup limits its agents to the listed repositories (none when unreadable)."""
        return bool(self.repositories) or self.unreadable

    def allows(self, repo: str) -> bool:
        return not self.restricted or repo.lower() in self.repositories

    def is_fixed_task(self, task_id: str) -> bool:
        """True when the workgroup names `task_id` as the fixed task of one of its repositories (CI-04)."""
        return any(task == task_id for _repo, task in self.fixed_tasks)


DEFAULTS = WorkgroupSettings(repositories=frozenset(), protected_branches=DEFAULT_PROTECTED, pr_draft_default=True)
UNREADABLE = WorkgroupSettings(
    repositories=frozenset(), protected_branches=DEFAULT_PROTECTED, pr_draft_default=True, unreadable=True
)


def _strings(value: object, pattern: re.Pattern[str], limit: int) -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise SettingsInvalid("list")
    for item in value:
        if not isinstance(item, str) or pattern.fullmatch(item) is None:
            raise SettingsInvalid("item")
    return list(value)


def _count(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise SettingsInvalid("count")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise SettingsInvalid("flag")
    return value


def _criteria(value: object) -> MergeCriteria:
    if not isinstance(value, Mapping) or not set(value) <= CRITERIA_KEYS:
        raise SettingsInvalid("merge_criteria")
    profile = value.get("verdict_profile", "review")
    if not isinstance(profile, str) or _PROFILE_RE.fullmatch(profile) is None:
        raise SettingsInvalid("verdict_profile")
    return MergeCriteria(
        passed_verdicts=_count(value.get("passed_verdicts", 0)),
        verdict_profile=profile,
        checks_green=_flag(value.get("checks_green", False)),
        github_approvals=_count(value.get("github_approvals", 0)),
    )


def _fixed_tasks(value: object) -> frozenset[tuple[str, str]]:
    if not isinstance(value, Mapping) or len(value) > MAX_REPOSITORIES:
        raise SettingsInvalid("fixed_tasks")
    for repo, task in value.items():
        if not isinstance(repo, str) or _REPO_RE.fullmatch(repo) is None:
            raise SettingsInvalid("fixed_tasks")
        if not is_uuid7(task):
            raise SettingsInvalid("fixed_tasks")
    return frozenset(value.items())


def parse(body: Mapping[str, object]) -> WorkgroupSettings:
    """The settings of a `settings.workgroup` body (`SettingsInvalid` for any other shape)."""
    if not KEYS <= set(body) <= KEYS | OPTIONAL_KEYS or not isinstance(body["pr_draft_default"], bool):
        raise SettingsInvalid("keys")
    return WorkgroupSettings(
        repositories=frozenset(_strings(body["repositories"], _REPO_RE, MAX_REPOSITORIES)),
        protected_branches=tuple(_strings(body["protected_branches"], _PATTERN_RE, MAX_PATTERNS)),
        pr_draft_default=body["pr_draft_default"],
        merge_criteria=_criteria(body.get("merge_criteria", {})),
        separate_duties=_flag(body.get("separate_duties", False)),
        unsigned_commits=_flag(body.get("unsigned_commits", False)),
        fixed_tasks=_fixed_tasks(body.get("fixed_tasks", {})),
    )


def signed_in_time(ts: object, received_at: object) -> bool:
    """True when the signed `ts` is at most `TIME_WINDOW_S` seconds after `received_at`, the time the hub received the
    event (module docstring); a time that does not parse is not in time."""
    try:
        signed, received = parse_time(ts), parse_time(received_at)
    except CryptoError:
        return False
    return signed <= received + timedelta(seconds=TIME_WINDOW_S)


async def keep(
    conn: AsyncConnection[Any],
    *,
    org_id: str,
    wg_id: str,
    event_id: str,
    scope_seq: int,
    author_sig: str,
    sealed: Mapping[str, object],
) -> bool:
    """Store the event when its signed header (`ts`, then the event ID) is later than the stored one of its
    workgroup, or when the stored one was signed more than `TIME_WINDOW_S` seconds ahead of the database clock (a row
    kept before the window applied, module docstring); True when it was stored."""
    cur = await conn.execute(
        "INSERT INTO runner.workgroup_settings (wg_id, org_id, event_id, scope_seq, author_sig, sealed)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id) DO UPDATE SET org_id = EXCLUDED.org_id,"
        " event_id = EXCLUDED.event_id, scope_seq = EXCLUDED.scope_seq, author_sig = EXCLUDED.author_sig,"
        " sealed = EXCLUDED.sealed"
        " WHERE (EXCLUDED.sealed -> 'header' ->> 'ts', EXCLUDED.event_id)"
        " > (runner.workgroup_settings.sealed -> 'header' ->> 'ts', runner.workgroup_settings.event_id)"
        " OR (runner.workgroup_settings.sealed -> 'header' ->> 'ts')::timestamptz"
        " > now() + make_interval(secs => %s)",
        (wg_id, org_id, event_id, scope_seq, author_sig, Jsonb(dict(sealed)), TIME_WINDOW_S),
    )
    return cur.rowcount == 1


async def load(conn: AsyncConnection[Any], storage_key: bytes, wg_id: str) -> WorkgroupSettings:
    """The settings of the latest verified event of the workgroup, else `DEFAULTS` (no list: every repository the
    owner's GitHub connection reaches, KOR-30).

    A stored event that no longer opens or parses (it was checked when it was stored) gives `UNREADABLE`, never a
    wider allow-list than the one it may have held."""
    cur = await conn.execute("SELECT author_sig, sealed FROM runner.workgroup_settings WHERE wg_id = %s", (wg_id,))
    row = await cur.fetchone()
    if row is None:
        return DEFAULTS
    body = await open_stored(conn, storage_key, wg_id, row[1], str(row[0]))
    try:
        return UNREADABLE if body is None else parse(body)
    except SettingsInvalid:
        return UNREADABLE
