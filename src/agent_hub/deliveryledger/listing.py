"""GitHub's list of a webhook's deliveries and its redelivery, as GitHub answers them (ADR-2032 S1a, S1c).

GitHub keeps for every webhook the list of its delivery attempts, newest first: each with its own ID (`id`, the one a
redelivery names), the delivery ID of `X-GitHub-Delivery` (`guid`; a redelivery keeps it), the time it was sent
(`delivered_at`), whether it was a redelivery, the status code the receiver answered (`status_code`, 0 when none came),
the event, the action and the installation and repository it names. For the webhook of a GitHub App the list is
`GET /app/hook/deliveries` with the App's JWT, which needs no permission (plan section 7), the redelivery of one
attempt `POST /app/hook/deliveries/{id}/attempts` (`attempts_path`), which GitHub answers `202`, and the webhook's
configuration `GET /app/hook/config` (`CONFIG_PATH`), whose `url` says where it posts.
`cursor` pages through the list; GitHub names the next page's cursor in the `Link` header (`rel="next"`). An
organization webhook has the same list under `/orgs/{org}/hooks/{id}/deliveries`, which needs the organization
permission "Webhooks", the credential of an exception from E-62 and KM-36 that is not granted: no source reads it
(`agent_hub.deliveryledger.sources`).

- `Source`: one webhook the hub may list - its key (`hook`), its `kind`, the `identity` GitHub counts its requests
  against (`app:<App ID>`, the App's JWT), `page(cursor)`, `redeliver(attempt_id)` (GitHub's `Answered` to the
  redelivery of one attempt), `content(attempt_id)` (GitHub's `Answered` and the body of its answer to the read of one
  attempt), `address()` (the URL the webhook posts to) and `budget(now)`, the points of the App's own
  limit its last answer left (0 while a rate limit holds the source, None while unknown). A source sends through a
  counted client of the hub
  (`agent_hub.github_calls`, ADR-2032 S0), turns every failure to send into `Failed` with a code, never an exception of
  the client library, and keeps a rate limit answer of its own requests to itself: it never puts the hold of another
  user of the App in place.
- `parse_page`: the attempts of one answer and the next cursor; an answer that is not GitHub's list is `Failed`
  (`hook_missing` for `404`, `unauthorized` for `401`, `rate_limited` for `403`/`429`, `cursor_refused` for
  `400`/`422`, GitHub's answer to a cursor it no longer takes, `invalid_answer` otherwise).
  An attempt whose fields are not GitHub's forms is left out; a field that is no event or action name is None.
- `content_of`: the content of one attempt (`GET /app/hook/deliveries/{id}`, `delivery_path`, with the App's JWT; the
  amendment of ADR-2032 of 2026-12-31): the delivery ID (`guid`), the headers GitHub sent and the payload, which GitHub
  answers as parsed JSON and not as the bytes it signed; None when GitHub's well-formed answer holds no payload, and
  `Failed` (`invalid_answer`) when the answer is not GitHub's form.
- `answered`: GitHub's answer to a redelivery as the ledger needs it (`Answered`): the status, when GitHub says to try
  again (`Retry-After` in seconds, or the reset of a limit whose `x-ratelimit-remaining` is 0) and whether it is a rate
  limit (every `429`, and a `403` naming a wait or no points left; the header names are lower case).
- `asked`: the outcome of such an answer (`ASKED`): `asked` for `200` to `202` (GitHub took it; the delivery itself is
  its echo, a new attempt of the same `guid`), `gone` for `404` and `422` (GitHub cannot send that attempt again:
  outside its three days, or the hook no longer exists), `rate_limited` for a rate limit, `unauthorized` for `401`,
  `forbidden` for every other `403` (the App may not ask), `server_error` for `5XX` (GitHub's own
  failure), `refused` for every other answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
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
CONFIG_PATH = "/app/hook/config"
"""The configuration of the App's own webhook, its `url` among it."""
ASKED = ("asked", "gone", "refused", "forbidden", "rate_limited", "unauthorized", "server_error")
"""The outcomes of a redelivery GitHub answered (`asked`)."""
MAX_ATTEMPT_ID = 2**63 - 1
"""The largest attempt ID the hub keeps (`bigint` of `hub.gh_delivery_gap.attempt_id`); a larger one is left out."""


@dataclass(frozen=True)
class Answered:
    """GitHub's answer to a redelivery (module docstring): its status, the time (epoch seconds) GitHub names to try
    again, and whether it is a rate limit."""

    status: int
    retry_at: float | None = None
    throttle: bool = False


def attempts_path(attempt_id: int) -> str:
    """The redelivery of the App webhook's attempt `attempt_id`."""
    return f"{DELIVERIES_PATH}/{attempt_id}/attempts"


def delivery_path(attempt_id: int) -> str:
    """The App webhook's attempt `attempt_id` with its content."""
    return f"{DELIVERIES_PATH}/{attempt_id}"


@dataclass(frozen=True)
class Content:
    """The content of one attempt (`content_of`): its delivery ID, the headers GitHub sent, names in lower case, and
    the payload."""

    delivery_id: str
    headers: dict[str, str]
    payload: dict[str, Any]


def content_of(body: bytes) -> Content | None:
    """The content of GitHub's answer to the read of one attempt, None when it holds none, `Failed` when it cannot be
    read (module docstring)."""
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        raise Failed("invalid_answer") from None
    request = found.get("request") if isinstance(found, dict) else None
    if not isinstance(request, dict) or not isinstance(found.get("guid"), str):
        raise Failed("invalid_answer")
    headers, payload = request.get("headers"), request.get("payload")
    if payload is None:
        return None
    if not isinstance(headers, dict) or not isinstance(payload, dict):
        raise Failed("invalid_answer")
    sent = {name.lower(): value for name, value in headers.items() if isinstance(value, str)}
    return Content(found["guid"], sent, payload)


def _digits(value: str | None) -> int | None:
    return int(value) if value is not None and value.isascii() and value.isdigit() and len(value) <= 12 else None


def answered(status: int, headers: Mapping[str, str], now: float) -> Answered:
    """`Answered` of a status and the headers of GitHub's answer at `now` (module docstring)."""
    after, remaining, reset = (
        _digits(headers.get("retry-after")),
        _digits(headers.get("x-ratelimit-remaining")),
        _digits(headers.get("x-ratelimit-reset")),
    )
    retry_at = now + after if after is not None else float(reset) if remaining == 0 and reset is not None else None
    throttle = status == 429 or (status == 403 and (after is not None or remaining == 0))
    return Answered(status, retry_at, throttle)


def asked(answer: Answered) -> str:
    """The outcome of GitHub's answer to a redelivery (module docstring)."""
    status = answer.status
    if 200 <= status <= 202:
        return "asked"
    if status in (404, 422):
        return "gone"
    if answer.throttle:
        return "rate_limited"
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "forbidden"
    return "server_error" if status >= 500 else "refused"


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

    @property
    def identity(self) -> str: ...

    def page(self, cursor: str | None) -> tuple[int, bytes, str | None]:
        """GitHub's answer to one list request: status, body and the `Link` header (None without one)."""
        ...

    def redeliver(self, attempt_id: int) -> Answered:
        """GitHub's answer to the redelivery of attempt `attempt_id` (module docstring)."""
        ...

    def content(self, attempt_id: int) -> tuple[Answered, bytes]:
        """GitHub's answer to the read of attempt `attempt_id` and its body (`content_of`)."""
        ...

    def address(self) -> str | None:
        """The URL the webhook posts to, None when GitHub names none (module docstring)."""
        ...

    def budget(self, now: float) -> int | None:
        """The points of the App's own limit the source's last answer left at `now` (module docstring)."""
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
        or attempt_id > MAX_ATTEMPT_ID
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
