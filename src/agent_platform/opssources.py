"""`platform source add|list|retire`: the sources of the operations page (ADR-4755).

- `add --kind hub_env --name <name> --origin https://<host>` or `add --kind live_tests --name <name>`: a platform
  operator registers a hub environment or the live tests of the platform (`POST /v1/platform/ops-sources`). The hub
  answers the report token once; the tool prints it only here and keeps nothing of it on this computer.
- `list`: every source with its stored results (`GET /v1/platform/ops-sources`; platform admins; `truncated` when
  retired ones were left out), never a token. A result past its `stale_at` is shown grey, as on the page.
- `retire <id>`: ends a source at once (`POST /v1/platform/ops-sources/{id}/retire`): its token is refused from then on.

The hub refuses anybody without the platform role (`forbidden`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_runner.crypto.encoding import format_time

PATH = "/v1/platform/ops-sources"
KINDS = ("hub_env", "live_tests")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
CREATED = ("id", "kind", "name", "origin", "token")


def add(account: Account, kind: str, name: str, origin: str | None) -> dict[str, Any]:
    """Register a source and answer it with its token (module docstring)."""
    if NAME_RE.fullmatch(name) is None:
        raise PlatformError("invalid_argument", field="name")
    if (kind == "hub_env") != (origin is not None) or (origin is not None and not origin.startswith("https://")):
        raise PlatformError("invalid_argument", field="origin")
    body = {"kind": kind, "name": name} if origin is None else {"kind": kind, "name": name, "origin": origin}
    answer = account.call("POST", PATH, body)
    if any(field not in answer for field in CREATED):
        raise unverified("response_invalid")
    return {field: answer[field] for field in CREATED}


def _shown(item: dict[str, Any], now: str) -> dict[str, Any]:
    """A result as it counts now: past its `stale_at` it is grey, whatever is stored."""
    stale = item.get("stale_at")
    return {**item, "state": "outdated", "colour": "grey"} if isinstance(stale, str) and stale <= now else item


def sources(account: Account, now: datetime) -> dict[str, Any]:
    answer = account.call("GET", PATH)
    found, truncated = answer.get("sources"), answer.get("truncated")
    if not isinstance(found, list) or not isinstance(truncated, bool):
        raise unverified("response_invalid")
    text = format_time(now)
    return {
        "sources": [{**source, "items": [_shown(item, text) for item in source.get("items", [])]} for source in found],
        "truncated": truncated,
    }


def _add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return add(account, args.kind, args.name, args.origin)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return sources(account, datetime.now(UTC))


def _retire(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return account.call("POST", f"{PATH}/{uuid_argument(args.id)}/retire", {})


def register(tree: Tree) -> None:
    source = tree.group(
        "source", "the sources of the operations page (platform operators)", tree.group("platform", "the platform")
    )
    sub = tree.command(
        source,
        "add",
        _add,
        "register a hub environment or the live tests; the report token is shown once",
        writes=True,
        example="agent-platform platform source add --kind hub_env --name hub-env-a --origin https://hub-a.example",
        words="quelle umgebung environment live tests token register",
        then="agent-platform platform source list",
    )
    sub.add_argument("--kind", required=True, choices=KINDS)
    sub.add_argument("--name", required=True, help="lower-case letters, digits and hyphens, at most 63")
    sub.add_argument("--origin", help="the public address of a hub environment, https only, without a path")
    tree.command(
        source,
        "list",
        _list,
        "every source with its newest results (never a token)",
        example="agent-platform platform source list",
        words="quellen umgebungen environments health operations",
    )
    sub = tree.command(
        source,
        "retire",
        _retire,
        "end a source at once; its token is refused from then on",
        writes=True,
        example="agent-platform platform source retire <source_id>",
        words="quellebeenden retire endsource",
    )
    sub.add_argument("id")
