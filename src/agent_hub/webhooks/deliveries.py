"""What a GitHub webhook delivery is to the platform (ADR-798 A1.1): its signature and the few fields it is routed
by. Pure functions, no database.

**Signature** (`signature_valid`): GitHub signs the raw body with the hook's secret, HMAC SHA-256, and sends
`X-Hub-Signature-256: sha256=<64 hex>`. The comparison is constant-time (`hmac.compare_digest`) against the digest
of each active secret; a missing, malformed or wrong header verifies against none.

**Fields** (`extract`): of the events in `EVENTS` only what routes the delivery - the action, the repository
(`owner/name` in lower case, GitHub's names ignore case), the head commit, the pull request number and a state - and
the time the payload names (`sent_at`, for the lag). Everything else of the payload is dropped.

| Event | Head commit | Number | State | Time |
|---|---|---|---|---|
| `check_run` | `check_run.head_sha` | first of `check_run.pull_requests` | `conclusion`, else `status` | `completed_at`, else `started_at` |
| `check_suite` | `check_suite.head_sha` | first of `check_suite.pull_requests` | `conclusion`, else `status` | `updated_at` |
| `workflow_run` | `workflow_run.head_sha` | first of `workflow_run.pull_requests` | `conclusion`, else `status` | `updated_at` |
| `status` | `sha` | - | `state` | `updated_at` |
| `pull_request`, `pull_request_review` | `pull_request.head.sha` | `pull_request.number` | `pull_request.state` | `pull_request.updated_at` |
| `issue_comment` | - | `issue.number` of a pull request's issue | - | `comment.updated_at` |
| `push` | `after` (none for a deleted branch) | - | - | `head_commit.timestamp` |
| `ping` | - | - | - | - |

**Owner** (`owner_of`): the GitHub owner the delivery speaks for - `repository.owner.login`, else `organization.login`
(an organization hook's `ping`), else `sender.login` - in lower case. A hook accepts only deliveries of its own owner
(`routes`), so whoever holds one hook's secret can speak only for that owner's repositories.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

EVENTS = frozenset(
    {
        "check_run",
        "check_suite",
        "workflow_run",
        "status",
        "pull_request",
        "pull_request_review",
        "issue_comment",
        "push",
        "ping",
    }
)
"""The events the platform subscribes to (the owner's checklist, ADR-798 A1.7); any other is acknowledged and
dropped."""
PREFIX = "sha256="
_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA_RE = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64})$")
_WORD_RE = re.compile(r"^[a-z_]{1,32}$")
_OWNER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}$")
_REPO_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$")
DELIVERY_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
MAX_NUMBER = 2**31 - 1


@dataclass(frozen=True)
class Delivery:
    """The routed fields of one delivery (module docstring)."""

    event: str
    action: str | None = None
    repo: str | None = None
    head_sha: str | None = None
    number: int | None = None
    state: str | None = None
    sent_at: datetime | None = None


def digest(secret: bytes, body: bytes) -> str:
    """The `X-Hub-Signature-256` value GitHub sends for `body` signed with `secret`."""
    return PREFIX + hmac.new(secret, body, hashlib.sha256).hexdigest()


def signature_valid(header: str | None, body: bytes, secrets: Iterable[bytes]) -> int | None:
    """The index in `secrets` of the secret that signed `body` (None when none did, or the header is missing or
    malformed). Every secret is compared, constant-time, so the time does not tell which one matched."""
    if header is None or not header.startswith(PREFIX) or _HEX_RE.fullmatch(header[len(PREFIX) :]) is None:
        return None
    found: int | None = None
    for index, secret in enumerate(secrets):
        if hmac.compare_digest(digest(secret, body).encode("ascii"), header.encode("ascii")) and found is None:
            found = index
    return found


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _word(value: object) -> str | None:
    return value if isinstance(value, str) and _WORD_RE.fullmatch(value) else None


def _sha(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if _SHA_RE.fullmatch(lowered) and lowered.strip("0") else None


def _number(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_NUMBER else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found.astimezone(UTC) if found.tzinfo is not None else None


def _first_number(items: object) -> int | None:
    for item in items if isinstance(items, list) else []:
        found = _number(_obj(item).get("number"))
        if found is not None:
            return found
    return None


def owner_of(payload: Mapping[str, Any]) -> str | None:
    """The GitHub owner the delivery speaks for, in lower case (module docstring)."""
    for found in (
        _obj(_obj(payload.get("repository")).get("owner")).get("login"),
        _obj(payload.get("organization")).get("login"),
        _obj(payload.get("sender")).get("login"),
    ):
        if isinstance(found, str) and _OWNER_RE.fullmatch(found.lower()):
            return found.lower()
    return None


def repo_of(payload: Mapping[str, Any]) -> str | None:
    """`owner/name` of the delivery's repository in lower case, None without one."""
    name = _obj(payload.get("repository")).get("full_name")
    if not isinstance(name, str) or _REPO_RE.fullmatch(name.lower()) is None:
        return None
    return name.lower()


def _run(event: str, payload: Mapping[str, Any], time_keys: tuple[str, ...]) -> Delivery:
    item = _obj(payload.get(event))
    state = _word(item.get("conclusion")) or _word(item.get("status"))
    sent = next((found for key in time_keys if (found := _time(item.get(key))) is not None), None)
    return Delivery(
        event,
        _word(payload.get("action")),
        repo_of(payload),
        _sha(item.get("head_sha")),
        _first_number(item.get("pull_requests")),
        state,
        sent,
    )


def extract(event: str, payload: Mapping[str, Any]) -> Delivery:
    """The routed fields of a delivery of `event` (module docstring); an event outside `EVENTS` keeps only its name."""
    action, repo = _word(payload.get("action")), repo_of(payload)
    if event == "check_run":
        return _run(event, payload, ("completed_at", "started_at"))
    if event in ("check_suite", "workflow_run"):
        return _run(event, payload, ("updated_at",))
    if event == "status":
        return Delivery(
            event, None, repo, _sha(payload.get("sha")), None, _word(payload.get("state")), _time(payload.get("updated_at"))
        )
    if event in ("pull_request", "pull_request_review"):
        pull = _obj(payload.get("pull_request"))
        return Delivery(
            event,
            action,
            repo,
            _sha(_obj(pull.get("head")).get("sha")),
            _number(pull.get("number")),
            _word(pull.get("state")),
            _time(pull.get("updated_at")),
        )
    if event == "issue_comment":
        issue = _obj(payload.get("issue"))
        number = _number(issue.get("number")) if issue.get("pull_request") is not None else None
        return Delivery(event, action, repo, None, number, None, _time(_obj(payload.get("comment")).get("updated_at")))
    if event == "push":
        return Delivery(
            event, None, repo, _sha(payload.get("after")), None, None, _time(_obj(payload.get("head_commit")).get("timestamp"))
        )
    return Delivery(event if _WORD_RE.fullmatch(event) else "other", action, repo)
