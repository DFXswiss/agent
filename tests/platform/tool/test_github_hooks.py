"""U-TOOL-github-hooks: `agent-platform github webhook create|list|retire` (ADR-798 addendum 1, A1.2 and A1.7).

The tool asks the hub for a hook of a GitHub owner and prints what to enter at GitHub (the secret only from the hub's
one answer), lists the hooks and ends one; a malformed owner or ID never reaches the hub, an answer without the
fields the checklist needs is refused, the hub's refusals are passed on."""

from __future__ import annotations

from typing import Any

from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .hubfake import HubFake, User

HOOK = {
    "id": "01930028-0000-7000-8000-000000000081",
    "owner": "example-org",
    "url": "https://hub.example/v1/github/webhooks",
    "content_type": "application/json",
    "events": ["check_run", "push"],
    "secret": "00" * 32,
    "rotated": [],
}


def test_create_prints_what_to_enter_at_github(tool: Tool, hub: HubFake, account: User) -> None:
    seen: list[Any] = []

    def created(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(body)
        return 200, {**HOOK, "extra": "not printed"}

    hub.hooks[("POST", "/v1/platform/github-hooks")] = created
    code, shown = tool.run("github", "webhook", "create", "--owner", "Example-Org")
    assert code == 0, shown
    shown.pop("ok", None)
    assert shown == HOOK
    assert seen == [{"owner": "Example-Org"}]
    # a malformed owner never reaches the hub
    assert tool.run("github", "webhook", "create", "--owner", "example-org/repo")[1]["error"] == "invalid_argument"
    assert len(seen) == 1
    # an answer without the secret is refused; the hub's refusal is passed on
    hub.hooks[("POST", "/v1/platform/github-hooks")] = lambda body, request: (200, {"id": HOOK["id"]})
    assert tool.run("github", "webhook", "create", "--owner", "example-org")[1]["reason"] == "response_invalid"
    hub.hooks[("POST", "/v1/platform/github-hooks")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("github", "webhook", "create", "--owner", "example-org")[1]["hub_error"] == "forbidden"


def test_create_with_an_app_asks_for_the_app_s_webhook(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-2032 S2: `--app` asks for the webhook of that App (`kind` `app`, `app_id`) and prints the kind and the App
    the hub names; a malformed App ID never reaches the hub."""
    seen: list[Any] = []

    def created(body: Any, request: Any) -> tuple[int, dict[str, Any]]:
        seen.append(body)
        return 200, {**HOOK, "kind": "app", "app_id": 6080269}

    hub.hooks[("POST", "/v1/platform/github-hooks")] = created
    code, shown = tool.run("github", "webhook", "create", "--owner", "example-org", "--app", "6080269")
    assert code == 0, shown
    shown.pop("ok", None)
    assert shown == {**HOOK, "kind": "app", "app_id": 6080269}
    assert seen == [{"owner": "example-org", "kind": "app", "app_id": 6080269}]
    for wrong in ("0", "-1", "app", "1" * 19, str(2**53), "9" * 16):
        refused = tool.run("github", "webhook", "create", "--owner", "x", "--app", wrong)[1]
        assert (refused["error"], refused.get("field")) == ("invalid_argument", "app"), wrong
    assert len(seen) == 1
    # Review 1 of #2092: the hub's bound itself, 2^53-1, reaches the hub
    assert tool.run("github", "webhook", "create", "--owner", "x", "--app", str(2**53 - 1))[0] == 0
    assert seen[-1] == {"owner": "x", "kind": "app", "app_id": 2**53 - 1}


def test_list_and_retire(tool: Tool, hub: HubFake, account: User) -> None:
    listed = [{"id": HOOK["id"], "owner": "example-org", "active": True, "deliveries": 3}]
    hub.hooks[("GET", "/v1/platform/github-hooks")] = lambda body, request: (200, {"hooks": listed, "truncated": True})
    code, shown = tool.run("github", "webhook", "list")
    assert code == 0, shown
    assert (shown["hooks"], shown["truncated"]) == (listed, True)
    hub.hooks[("GET", "/v1/platform/github-hooks")] = lambda body, request: (200, {"hooks": {}, "truncated": False})
    assert tool.run("github", "webhook", "list")[1]["reason"] == "response_invalid"
    hub.hooks[("GET", "/v1/platform/github-hooks")] = lambda body, request: (200, {"hooks": listed})
    assert tool.run("github", "webhook", "list")[1]["reason"] == "response_invalid"
    hook_id = uuid7()
    hub.hooks[("POST", f"/v1/platform/github-hooks/{hook_id}/retire")] = lambda body, request: (
        200,
        {"id": hook_id, "retired": True},
    )
    code, shown = tool.run("github", "webhook", "retire", "--id", hook_id)
    assert code == 0, shown
    assert (shown["id"], shown["retired"]) == (hook_id, True)
    assert tool.run("github", "webhook", "retire", "--id", "not-an-id")[1]["error"] == "invalid_argument"
