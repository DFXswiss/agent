"""`github webhook create|list|retire`: GitHub's webhooks into the hub (ADR-798 A1.2 and A1.7).

- `create --owner <login>`: a platform operator asks the hub for a hook of the GitHub owner (an organization or a user
  account; `POST /v1/platform/github-hooks`). The hub makes the secret itself and answers it once; the tool prints
  what to enter at GitHub - `url`, `content_type`, `secret`, `events` - and `rotated` (older hooks of the owner that
  stay valid one more day). The secret is printed only here and is stored only in the hub's database; nothing of it is
  kept on this computer.
- `list`: the newest 100 hooks with their deliveries and the last one (`GET /v1/platform/github-hooks`; platform
  admins; `truncated` when older ones were left out), never a secret.
- `retire --id <hook_id>`: ends a hook at once (`POST /v1/platform/github-hooks/{id}/retire`); its row and its
  deliveries stay.

The hub refuses anybody without the platform role (`forbidden`).
"""

from __future__ import annotations

import re
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument

OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
CREATED = ("id", "owner", "url", "content_type", "events", "secret", "rotated")


def create(account: Account, owner: str) -> dict[str, Any]:
    """A new hook of `owner` and what to enter at GitHub (module docstring)."""
    if OWNER_RE.fullmatch(owner) is None:
        raise PlatformError("invalid_argument", field="owner")
    answer = account.call("POST", "/v1/platform/github-hooks", {"owner": owner})
    if any(name not in answer for name in CREATED):
        raise unverified("response_invalid")
    return {name: answer[name] for name in CREATED}


def hooks(account: Account) -> dict[str, Any]:
    answer = account.call("GET", "/v1/platform/github-hooks")
    found, truncated = answer.get("hooks"), answer.get("truncated")
    if not isinstance(found, list) or not isinstance(truncated, bool):
        raise unverified("response_invalid")
    return {"hooks": found, "truncated": truncated}


def retire(account: Account, hook_id: str) -> dict[str, Any]:
    return account.call("POST", f"/v1/platform/github-hooks/{hook_id}/retire", {})


def _create(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return create(account, args.owner)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return hooks(account)


def _retire(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return retire(account, uuid_argument(args.id))


def register(tree: Tree) -> None:
    group = tree.group("github", "the GitHub connection")
    webhook = tree.group("webhook", "GitHub's webhooks into the hub (platform operators)", group)
    sub = tree.command(
        webhook,
        "create",
        _create,
        "a webhook of a GitHub owner: the URL, the secret (shown once) and the events to enter at GitHub",
        writes=True,
        example="agent-platform github webhook create --owner example-org",
        words="webhook hook geheimnis secret ereignisse events",
        then="agent-platform github webhook list",
    )
    sub.add_argument("--owner", required=True, help="the GitHub organization or user account")
    tree.command(
        webhook,
        "list",
        _list,
        "every GitHub webhook with its deliveries (never a secret)",
        example="agent-platform github webhook list",
        words="webhooks hooks zustellungen deliveries",
    )
    sub = tree.command(
        webhook,
        "retire",
        _retire,
        "end a GitHub webhook at once",
        writes=True,
        example="agent-platform github webhook retire --id <hook_id>",
        words="webhookbeenden retire endhook",
    )
    sub.add_argument("--id", required=True)
