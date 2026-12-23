"""GitHub's list of a webhook's deliveries and its redelivery, as GitHub answers them (ADR-2032 S1a, S1c).

GitHub keeps for every webhook the list of its delivery attempts, newest first: each with its own ID (`id`, the one a
redelivery names), the delivery ID of `X-GitHub-Delivery` (`guid`; a redelivery keeps it), the time it was sent
(`delivered_at`), whether it was a redelivery, the status code the receiver answered (`status_code`, 0 when none came),
the event, the action and the installation and repository it names. For the webhook of a GitHub App the list is
`GET /app/hook/deliveries` with the App's JWT, which needs no permission (plan section 7), and the redelivery of one
attempt `POST /app/hook/deliveries/{id}/attempts` (`attempts_path`), which GitHub answers `202`.
`cursor` pages through the list; GitHub names the next page's cursor in the `Link` header (`rel="next"`). An
organization webhook has the same list under `/orgs/{org}/hooks/{hook_id}/deliveries` and the same redelivery under
`.../deliveries/{id}/attempts`, which need the organization permission "Webhooks" of open decision O-3: only the
sources of `agent_hub.deliveryledger.sources.organization_hooks` read them, behind a switch of their own.

- `Source`: one webhook the hub may list - its key (`hook`), its `kind`, `page(cursor)`, `redeliver(attempt_id)` (the
  status GitHub answered the redelivery of one attempt) and `budget(now)`, the points of the limit its requests spend
  that its own last answer left (0 while a rate limit holds the source, None while unknown). A source sends through a
  counted client of the hub (`agent_hub.github_calls`, ADR-2032 S0), turns every failure to send into `Failed` with a
  code, never an exception of the client library, and keeps a rate limit answer of its own requests to itself: it
  never puts the hold of another user of the App in place.
- `parse_page`: the attempts of one answer and the next cursor; an answer that is not GitHub's list is `Failed`
  (`hook_missing` for `404`, `unauthorized` for `401`, `rate_limited` for `403`/`429`, `cursor_refused` for
  `400`/`422`, GitHub's answer to a cursor it no longer takes, `invalid_answer` otherwise).
  An attempt whose fields are not GitHub's forms is left out; a field that is no event or action name is None.
- `asked`: the outcome of GitHub's answer to a redelivery (`ASKED`): `asked` for `200` to `202` (GitHub took it; the
  delivery itself is its echo, a new attempt of the same `guid`), `gone` for `404` and `422` (GitHub cannot send that
  attempt again: outside its three days, or the hook no longer exists), `rate_limited` for `403` and `429`,
  `unauthorized` for `401`, `refused` for every other answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

PER_PAGE = 100
"""Attempts per list request, GitHub's largest page."""
DELIVERIES_PATH = "/app/hook/deliveries"
"""The list of the App's own webhook (GitHub's REST API, "Webhooks" of "Apps")."""
CODES = (
    "hook_missing",
    "unauthorized",
    "rate_limited",
    "cursor_refused",
    "invalid_answer",
    "timeout",
    "unreachable",
    "throttled",
)
"""The codes of a failed list request of this module and of the reader App's source (`github_access`); the provider's
source passes on its own codes as well (`DfxAppError`, such as `unverified`)."""
ASKED = ("asked", "gone", "rate_limited", "unauthorized", "refused")
"""The outcomes of a redelivery GitHub answered (`asked`)."""


def attempts_path(attempt_id: int) -> str:
    """The redelivery of the App webhook's attempt `attempt_id`."""
    return f"{DELIVERIES_PATH}/{attempt_id}/attempts"


def asked(status: int) -> str:
    """The outcome of GitHub's answer to a redelivery (module docstring)."""
    if 200 <= status <= 202:
        return "asked"
    if status in (404, 422):
        return "gone"
    if status in (403, 429):
        return "rate_limited"
    return "unauthorized" if status == 401 else "refused"


_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CURSOR_RE = re.compile(r"^[A-Za-z0-9_=+/.-]{1,256}$")
_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')


class Failed(Exception):
    """A list request that GitHub did not answer as asked; `code` names why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Attempt:
    """One listed attempt (module docstring)."""

    id: int
    delivery_id: str
    delivered_at: datetime
    redelivery: bool
    status_code: int
    event: str | None
    action: str | None
    installation_id: int | None
    repository_id: int | None


@dataclass(frozen=True)
class Page:
    """The attempts of one list answer, newest first, and the cursor of the next page (None: the list ends)."""

    attempts: tuple[Attempt, ...]
    next_cursor: str | None


class Source(Protocol):
    """One webhook whose list of deliveries the hub may read (module docstring)."""

    @property
    def hook(self) -> str: ...

    @property
    def kind(self) -> str: ...

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        """GitHub's answer to one list request: status, body and the `Link` header (None without one)."""
        ...

    def redeliver(self, attempt_id: int) -> int:
        """GitHub's status of the redelivery of attempt `attempt_id` (module docstring)."""
        ...

    def budget(self, now: float) -> int | None:
        """The points of the limit the source's requests spend that its last answer left at `now` (module
        docstring)."""
        ...


def _positive(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _name(value: object) -> str | None:
    return value if isinstance(value, str) and _NAME_RE.fullmatch(value) else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if found.tzinfo is None else found


def attempt_of(item: object) -> Attempt | None:
    """One attempt of GitHub's list, None when its fields are not GitHub's forms."""
    if not isinstance(item, dict):
        return None
    attempt_id, guid, at = _positive(item.get("id")), item.get("guid"), _time(item.get("delivered_at"))
    status = item.get("status_code")
    if (
        attempt_id is None
        or not isinstance(guid, str)
        or _ID_RE.fullmatch(guid) is None
        or at is None
        or not isinstance(status, int)
        or isinstance(status, bool)
        or not 0 <= status <= 999
    ):
        return None
    return Attempt(
        attempt_id,
        guid,
        at,
        item.get("redelivery") is True,
        status,
        _name(item.get("event")),
        _name(item.get("action")),
        _positive(item.get("installation_id")),
        _positive(item.get("repository_id")),
    )


def next_cursor(link: str | None) -> str | None:
    """The cursor of the page `rel="next"` of a `Link` header, None when there is none or it is no cursor."""
    found = _NEXT_RE.search(link or "")
    if found is None:
        return None
    values = parse_qs(urlsplit(found.group(1)).query).get("cursor", [])
    return values[0] if len(values) == 1 and _CURSOR_RE.fullmatch(values[0]) else None


def parse_page(status: int, body: bytes, link: str | None) -> Page:
    """The attempts and the next cursor of a list answer (module docstring)."""
    if status == 404:
        raise Failed("hook_missing")
    if status == 401:
        raise Failed("unauthorized")
    if status in (403, 429):
        raise Failed("rate_limited")
    if status in (400, 422):
        raise Failed("cursor_refused")
    try:
        items = json.loads(body) if status == 200 else None
    except (ValueError, RecursionError):
        items = None
    if not isinstance(items, list):
        raise Failed("invalid_answer")
    attempts = tuple(found for found in (attempt_of(item) for item in items) if found is not None)
    return Page(attempts, next_cursor(link))
