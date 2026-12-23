"""What one stored GitHub delivery says of an App's installations (ADR-2032 S5a; github-request-inventory.md sections
3 and 4.1, webhook-facts.md table G). Pure functions, no database.

`read(event, payload)` gives the `Facts` of one delivery, or raises `Missing` with the path of a field a known event's
payload lacks:

- **`installation`** `created`, `deleted`, `suspend`, `unsuspend` and `new_permissions_accepted`: the installation
  object (`Installation`) with its account (`Owner`); `created` also the repositories it holds (`listed`), None when the
  payload carries no list (the set is then unknown until the installation's read, `walk`).
- **`installation_repositories`** `added` and `removed`: the installation object, the selection the payload names at
  its top (`selection`) and the repositories added and removed. When the selection changes GitHub leaves an array
  empty (cap 19 of the plan, note 5 of webhook-facts.md), which `walk` reads as a set no longer known.
- **`installation_target`** `renamed`: the installation's ID and its account under its new login (`owner`).
- **`repository`** `created`, `deleted`, `renamed` and `transferred` that name an installation (an App's webhook names
  the installation it was sent for): the repository (`repository`) and what the action does to the installation's set
  (`change`: `added`, `removed` or `renamed`). For an installation of selected repositories GitHub names an added or
  removed repository with `installation_repositories`, so `walk` applies `added` only to an installation of every
  repository.

Every other event, an action these events do not name and a `repository` delivery without an installation are skipped
and counted by their name (`Facts.skipped`). A time is GitHub's ISO text or a Unix time (both stand in GitHub's schema
of the installation object); names and logins are kept in lower case, as `hub.gh_repo` keeps them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

EVENTS = ("installation", "installation_repositories", "installation_target", "repository")
"""The events the walk reads, in the order of the partial index `github_delivery_raw_installations`."""
INSTALLATION_ACTIONS = frozenset({"created", "deleted", "suspend", "unsuspend", "new_permissions_accepted"})
REPOSITORIES_ACTIONS = frozenset({"added", "removed"})
TARGET_ACTIONS = frozenset({"renamed"})
REPOSITORY_ACTIONS = frozenset({"created", "deleted", "renamed", "transferred"})
ACTIONS: Mapping[str, frozenset[str]] = {
    "installation": INSTALLATION_ACTIONS,
    "installation_repositories": REPOSITORIES_ACTIONS,
    "installation_target": TARGET_ACTIONS,
    "repository": REPOSITORY_ACTIONS,
}
LOGIN_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
FULL_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")
PERMISSION_RE = re.compile(r"[a-z][a-z0-9_]{0,63}:[a-z][a-z_]{0,15}")
EVENT_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
ACTION_RE = EVENT_RE
KINDS = {"Organization": "organization", "User": "user", "Enterprise": "enterprise"}
"""GitHub's account types (`account.type`, `target_type`) as `hub.gh_owner.kind` keeps them."""


class Missing(ValueError):
    """A known event's payload lacks a field the walk needs (`field` its path)."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


@dataclass(frozen=True)
class Owner:
    """A GitHub account an installation belongs to (`hub.gh_owner`)."""

    id: int
    login: str
    kind: str


@dataclass(frozen=True)
class Installation:
    """An installation as the payload names it (`hub.gh_installation`); `app_id` None when the payload names no App."""

    id: int
    app_id: int | None
    account: Owner
    target_type: str | None
    selection: str | None
    permissions: tuple[str, ...]
    events: tuple[str, ...]
    suspended: bool
    as_of: datetime | None


@dataclass(frozen=True)
class Repo:
    """A repository of an installation (`hub.gh_installation_repo`)."""

    id: int
    full_name: str


@dataclass(frozen=True)
class Facts:
    """Everything one delivery says of an installation (module docstring)."""

    action: str = ""
    installation_id: int | None = None
    installation: Installation | None = None
    selection: str | None = None
    listed: tuple[Repo, ...] | None = None
    added: tuple[Repo, ...] = ()
    removed: tuple[Repo, ...] = ()
    owner: Owner | None = None
    repository: Repo | None = None
    change: str | None = None
    skipped: str | None = None


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**63 else None


def _time(value: object) -> datetime | None:
    """GitHub's time of the installation object: ISO text, or a Unix time in seconds (both in GitHub's schema)."""
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**37:
        return datetime.fromtimestamp(value, UTC)
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return found.astimezone(UTC) if found.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _login(value: object) -> str | None:
    found = value.lower() if isinstance(value, str) else None
    return found if found is not None and LOGIN_RE.fullmatch(found) else None


def owner(item: Mapping[str, Any], field: str) -> Owner:
    """The account of a payload (an enterprise names its `slug`, every other account its `login`)."""
    found_id = _id(item.get("id"))
    login = _login(item.get("login")) or _login(item.get("slug"))
    kind = KINDS.get(str(item.get("type") or ""))
    if found_id is None or login is None or kind is None:
        raise Missing(field)
    return Owner(found_id, login, kind)


def repo(item: object, field: str) -> Repo:
    """A repository entry of a payload: its ID and full name."""
    entry = _obj(item)
    found_id = _id(entry.get("id"))
    name = entry.get("full_name")
    full_name = name.lower() if isinstance(name, str) else ""
    if found_id is None or not FULL_NAME_RE.fullmatch(full_name):
        raise Missing(field)
    return Repo(found_id, full_name)


def repos(value: object, field: str) -> tuple[Repo, ...]:
    """A list of repository entries; `Missing` when it is no list or an entry is incomplete."""
    if not isinstance(value, list):
        raise Missing(field)
    return tuple(repo(item, field) for item in value)


def _permissions(value: object) -> tuple[str, ...]:
    entries = _obj(value)
    found = (f"{name}:{level}" for name, level in entries.items() if isinstance(level, str))
    return tuple(sorted(item for item in found if PERMISSION_RE.fullmatch(item)))


def _events(value: object) -> tuple[str, ...]:
    entries = value if isinstance(value, list) else []
    return tuple(sorted({item for item in entries if isinstance(item, str) and EVENT_RE.fullmatch(item)}))


def _selection(value: object) -> str | None:
    return value if value in ("all", "selected") else None


def installation(item: Mapping[str, Any]) -> Installation:
    """The installation object of an `installation` or `installation_repositories` payload."""
    found_id = _id(item.get("id"))
    if found_id is None:
        raise Missing("installation.id")
    return Installation(
        found_id,
        _id(item.get("app_id")),
        owner(_obj(item.get("account")), "installation.account"),
        KINDS.get(str(item.get("target_type") or "")),
        _selection(item.get("repository_selection")),
        _permissions(item.get("permissions")),
        _events(item.get("events")),
        item.get("suspended_at") is not None,
        _time(item.get("updated_at")),
    )


def _skipped(event: str, action: object) -> Facts:
    named = action if isinstance(action, str) and ACTION_RE.fullmatch(action) else "unknown"
    return Facts(skipped=f"{event}.{named}")


def read(event: str, payload: Mapping[str, Any]) -> Facts:
    """The facts of one delivery (module docstring); `Missing` for a known event without a field it needs."""
    action = payload.get("action")
    known = ACTIONS.get(event)
    if known is None:
        return Facts(skipped=event)
    if not isinstance(action, str) or action not in known:
        return _skipped(event, action)
    item = _obj(payload.get("installation"))
    if event == "installation":
        found = installation(item)
        entries = payload.get("repositories")
        listed = repos(entries, "repositories") if action == "created" and isinstance(entries, list) else None
        return Facts(action, found.id, found, listed=listed)
    if event == "installation_repositories":
        found = installation(item)
        return Facts(
            action,
            found.id,
            found,
            selection=_selection(payload.get("repository_selection")),
            added=repos(payload.get("repositories_added"), "repositories_added"),
            removed=repos(payload.get("repositories_removed"), "repositories_removed"),
        )
    installation_id = _id(item.get("id"))
    if event == "installation_target":
        if installation_id is None:
            raise Missing("installation.id")
        return Facts(action, installation_id, owner=owner(_obj(payload.get("account")), "account"))
    if installation_id is None:  # a repository's delivery of a webhook that is no App's: nothing of an installation
        return Facts(skipped="repository.no_installation")
    found_repo = repo(payload.get("repository"), "repository")
    change = {"created": "added", "deleted": "removed", "renamed": "renamed", "transferred": "added"}[action]
    return Facts(action, installation_id, repository=found_repo, change=change)
