"""The registration's side of the Git mirror (ADR-4717, ADR-5951): the repository this device names to the hub, and the
hub's tickets.

The hub decides whether an operation may use the mirror (`agent_hub.gitmirror.grant`); this device names the repository
and keeps the answer, nothing more. It knows no address of a mirror and keeps no list of repositories.

- `field(op_type, params, enabled=)`: `git_mirror: {repo}` of the registration, the repository as the session named it,
  for the three types that read whole commits by their SHA (`TYPES`); empty for everything else. Only toward a hub that
  takes it and answers this device tickets (`hub_takes`: `limits.api` `HUB_API` and `limits.git_mirror` true), so no
  repository is named where nothing follows from it.
- `session_field(op_type, params, enabled=)`: `git_session: {repo}` in the same form, for a ticket for the session's own
  git data in the mirror: those three types read it, `github.commit` and `github.push` write it (`SESSION_TYPES`). Only
  toward a hub that also takes this one (`hub_keeps`: `limits.api` `SESSION_API`).
- `parse(value)`: the hub's answer `{url, ticket}` to either, None when absent; `ValueError` for any other form. The
  pipeline keeps it with the operation's checks under the name of its field, where the executor finds it (`kept`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

TYPES = frozenset({"github.checkout", "github.bundle", "github.merge_base"})
DATA = "git_mirror"
"""The key of the fact in the registration, of the hub's answer and of what is kept in the operation's `checked`."""
HUB_API = 24
"""`limits.api` of a hub that takes `git_mirror` in a registration."""
SESSION_TYPES = TYPES | {"github.commit", "github.push"}
SESSION_DATA = "git_session"
"""`DATA` of the ticket for the session's own git data."""
SESSION_API = 26
"""`limits.api` of a hub that takes `git_session` in a registration."""
REPO_RE = re.compile(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}")
URL_RE = re.compile(r"https?://[a-z0-9.-]{1,253}(?::[0-9]{1,5})?")
TICKET_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
TICKET_MAX = 2048


def _offers(desired: Mapping[str, Any] | None, api: int) -> bool:
    found = None if desired is None else desired.get("limits")
    if not isinstance(found, Mapping) or found.get(DATA) is not True:
        return False
    value = found.get("api")
    return isinstance(value, int) and not isinstance(value, bool) and value >= api


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The registration names `git_mirror` (module docstring)."""
    return _offers(desired, HUB_API)


def hub_keeps(desired: Mapping[str, Any] | None) -> bool:
    """The registration names `git_session` (module docstring)."""
    return _offers(desired, SESSION_API)


def _named(params: Mapping[str, Any]) -> dict[str, str] | None:
    repo = params.get("repo")
    return {"repo": repo} if isinstance(repo, str) and REPO_RE.fullmatch(repo) else None


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`git_mirror` of a registration that passed the local checks (module docstring)."""
    named = _named(params) if enabled and op_type in TYPES else None
    return {} if named is None else {DATA: named}


def session_field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`git_session` of a registration that passed the local checks (module docstring)."""
    named = _named(params) if enabled and op_type in SESSION_TYPES else None
    return {} if named is None else {SESSION_DATA: named}


def _valid(value: object) -> dict[str, str] | None:
    if not isinstance(value, Mapping) or set(value) != {"url", "ticket"}:
        return None
    url, ticket = value["url"], value["ticket"]
    if not isinstance(url, str) or URL_RE.fullmatch(url) is None:
        return None
    if not isinstance(ticket, str) or len(ticket) > TICKET_MAX or TICKET_RE.fullmatch(ticket) is None:
        return None
    return {"url": url, "ticket": ticket}


def parse(value: object) -> dict[str, str] | None:
    """The hub's answer (module docstring)."""
    if value is None:
        return None
    found = _valid(value)
    if found is None:
        raise ValueError("decision")
    return found


def kept(checked: Mapping[str, Any] | None, name: str = DATA) -> dict[str, str] | None:
    """The answer the pipeline kept with the operation's checks under `name`, None without one."""
    return _valid((checked or {}).get(name))
