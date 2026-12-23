"""`github webhook create|list|retire`: GitHub's webhooks into the hub (ADR-798 A1.2 and A1.7).

- `create --owner <login>`: a platform operator asks the hub for a hook of the GitHub owner (an organization or a user
  account; `POST /v1/platform/github-hooks`). The hub makes the secret itself and answers it once; the tool prints
  what to enter at GitHub - `url`, `content_type`, `secret`, `events` - and `rotated` (older hooks of the owner that
  stay valid one more day). The secret is printed only here and is stored only in the hub's database; nothing of it is
  kept on this computer. With `--app <app id>` (since 2026-12-22, ADR-1937 section 4.3, ADR-2032 S2) the hook is the
  webhook of that GitHub App (`kind` `app`): `--owner` names the account the App belongs to, the secret goes into the
  App's settings, and the hub accepts its deliveries for an installation of the App that a public organization of the
  platform has bound (an unverified choice until ADR-2032 S5; until then such deliveries are stored and fed, never
  handed to the pull reader) - only while the hub's switch `github_hook_kinds` is on (else `request_invalid`).
- `list`: the newest 100 hooks with their deliveries and the last one (`GET /v1/platform/github-hooks`; platform
  admins; `truncated` when older ones were left out), with their kind and an `app` hook's App, never a secret.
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
APP_ID_RE = re.compile(r"^[1-9][0-9]{0,15}$")
"""A GitHub App's numeric ID as `--app` takes it: at most 16 digits, the length of 2^53-1; `MAX_APP_ID` bounds it."""
MAX_APP_ID = 2**53 - 1
"""The hub's bound of an App's ID (a safe integer, `POST /v1/platform/github-hooks`)."""
CREATED = ("id", "owner", "url", "content_type", "events", "secret", "rotated")
KINDS = ("kind", "app_id")
"""Printed when the hub names them: a hub before the kinds (ADR-2032 S2) answers neither, and its hook is an owner's."""


def create(account: Account, owner: str, app_id: str | None = None) -> dict[str, Any]:
    """A new hook of `owner` and what to enter at GitHub (module docstring); with `app_id` the webhook of that App."""
    if OWNER_RE.fullmatch(owner) is None:
        raise PlatformError("invalid_argument", field="owner")
    body: dict[str, Any] = {"owner": owner}
    if app_id is not None:
        if APP_ID_RE.fullmatch(app_id) is None or int(app_id) > MAX_APP_ID:
            raise PlatformError("invalid_argument", field="app")
        body.update(kind="app", app_id=int(app_id))
    answer = account.call("POST", "/v1/platform/github-hooks", body)
    if any(name not in answer for name in CREATED):
        raise unverified("response_invalid")
    return {name: answer[name] for name in (*CREATED, *KINDS) if name in answer}


def hooks(account: Account) -> dict[str, Any]:
    answer = account.call("GET", "/v1/platform/github-hooks")
    found, truncated = answer.get("hooks"), answer.get("truncated")
    if not isinstance(found, list) or not isinstance(truncated, bool):
        raise unverified("response_invalid")
    return {"hooks": found, "truncated": truncated}


def retire(account: Account, hook_id: str) -> dict[str, Any]:
    return account.call("POST", f"/v1/platform/github-hooks/{hook_id}/retire", {})


def _create(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return create(account, args.owner, args.app)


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
    sub.add_argument(
        "--app", help="the numeric ID of a GitHub App: the hook is that App's webhook, --owner the App's account"
    )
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
