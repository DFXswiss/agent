"""The two forms a hub answers the lists of subscriptions in (PR-3381), for the small in-memory hubs of the tool's
tests: `list=one` with both providers in one array and one shape, or the refusal of a hub before it.

A test's hub keeps its answers in the form of before; `asked` says which form a request wants, `refusal` is the answer
of an older hub to the unknown parameter, and `mine` and `of_org` turn an answer into the one list, as
`agent_hub.subscriptions.onelist` builds it. The rows stand in the order the test's hub holds them.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlencode

from agent_platform.errors import PlatformError

Json = dict[str, Any]
FIRST_KIND = "claude_subscription"
SECOND_KIND = "openai_subscription"
FORMS = ("one-list", "older-hub")
"""The names of both hubs in a parametrised test."""
NAMELESS = "0193002d-0000-7000-8000-00000000dead"
"""The ID the hub names of a record whose own header holds none: the hub knows its row by itself."""
TS = "2026-12-21T12:00:00.000Z"
SHAPE: Json = {
    "use": {"pool": False, "orgs": []},
    "reading": None,
    "state": None,
    "fable_state": None,
    "duplicate": None,
    "need": None,
    "limits": [],
    "failure": None,
}
"""The fields of a row beside its identity, for a subscription that serves its owner and has no measurement yet."""


def asked(path: str) -> tuple[str, bool]:
    """The path without `list=one`, and whether the request named it."""
    base, _, query = path.partition("?")
    named = parse_qsl(query)
    rest = [(name, value) for name, value in named if (name, value) != ("list", "one")]
    return base + (f"?{urlencode(rest)}" if rest else ""), len(rest) < len(named)


def refusal() -> PlatformError:
    """The answer of a hub that does not know `list`: `400 request_invalid` without a pointer."""
    return PlatformError("hub_refused", hub_error="request_invalid", status=400)


def record_id(record: Any) -> str:
    """The ID the hub names of a sealed record, also of one a test malformed."""
    header = record.get("header") if isinstance(record, dict) else None
    found = header.get("id") if isinstance(header, dict) else None
    return found if isinstance(found, str) else NAMELESS


def first(row: Json) -> Json:
    """A row of the first provider in the one shape."""
    named = {"duplicate": False, "kind": FIRST_KIND, "provider": "claude", "own_use": row.get("primary") is True}
    return {**SHAPE, **named, **row}


def second(item: Json, owner: str) -> Json:
    """A sealed record of the second provider, `{record, ...}` as the hub listed it before, in the one shape."""
    record = item["record"]
    header = record.get("header") if isinstance(record, dict) else None
    signed = header if isinstance(header, dict) else {}
    return {
        **SHAPE,
        "id": record_id(record),
        "kind": SECOND_KIND,
        "provider": "openai",
        "owner_id": owner,
        "primary": True,
        "own_use": item.get("primary", True),
        "version": signed.get("version", 1),
        "epoch": signed.get("epoch", 1),
        "created_at": TS,
        "updated_at": TS,
        **{name: value for name, value in item.items() if name not in ("record", "kind")},
    }


def mine(answer: Json, own: list[Json], user: str) -> Json:
    """`GET /v1/me/subscriptions?list=one`: `answer` with the user's records `own` of the second provider."""
    rows = [*(first(row) for row in answer["subscriptions"]), *(second(item, user) for item in own)]
    return {**answer, "subscriptions": rows}


def of_org(answer: Json, org: str, *, sealed: bool) -> Json:
    """`GET /v1/orgs/{org}/subscriptions?list=one`, with `sealed` every sealed record in `records`."""
    listed = {name: value for name, value in answer.items() if name != "program_records"}
    others = answer.get("program_records") or []
    ours = [item for item in others if item["kind"] == SECOND_KIND]
    listed["subscriptions"] = [
        *(first(row) for row in answer["subscriptions"]),
        *(second(item, org) for item in ours),
    ]
    kas = next((item for item in others if item["kind"] == "kas"), None)
    listed["kas"] = None if kas is None else {"kind": "kas", "record": kas["record"]}
    if sealed:
        named = [{"id": record_id(item["record"]), "record": item["record"]} for item in ours]
        listed["records"] = [*answer.get("records", []), *named]
    return listed
