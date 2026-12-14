"""U-TOOL (ADR-1027): `agent-platform wg agent-default show|set` - the default combination of agent program, provider
family, access kind and model that new tasks of a workgroup take (the hub's `GET /v1/workgroups/{wg}` and
`PUT /v1/workgroups/{wg}/agent-default`). The tool holds no copy of the table of allowed combinations: the hub checks
them, and a hub with the feature off answers neither field."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import Tool
from .hubfake import HubFake, User
from .seeding import default_wg

DEFAULT = {
    "agent_program": "claude-code",
    "provider_family": "claude",
    "access_kind": "subscription",
    "model_id": None,
    "set_by": None,
    "set_at": None,
}
TABLE = [
    {
        "agent_program": "claude-code",
        "provider_family": "claude",
        "access_kind": "subscription",
        "runtime_feature": None,
        "relayed": False,
    }
]


def _serve(hub: HubFake, *, on: bool = True) -> list[Any]:
    """The two routes of the hub (only `GET` names the fields while the feature is on); the bodies of every `PUT`."""
    puts: list[Any] = []
    state = {"default": dict(DEFAULT)}

    def get(request: Any, body: Any, wg: str) -> tuple[int, Any]:
        found: dict[str, Any] = {"wg_id": wg}
        if on:
            found.update(agent_default=state["default"], agent_combinations=TABLE)
        return 200, found

    def put(request: Any, body: Any, wg: str) -> tuple[int, Any]:
        puts.append(body)
        if body["agent_program"] == "other":
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/agent_program"]}}
        state["default"] = {**body, "set_by": request.user, "set_at": "2026-12-12T10:00:00.000Z"}
        return 200, {"agent_default": state["default"], "agent_combinations": TABLE}

    hub.routes.extend(
        [
            ("GET", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)", get),
            ("PUT", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/agent-default", put),
        ]
    )
    return puts


def test_show_and_set(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    puts = _serve(hub)
    shown = tool.run("wg", "agent-default", "show", "--wg", wg)[1]
    assert shown == {"ok": True, "wg_id": wg, "agent_default": DEFAULT, "agent_combinations": TABLE}
    changed = tool.run(
        "wg", "agent-default", "set", "--wg", wg, "--program", "codex-app-server", "--family", "openai",
        "--access", "api_key",
    )[1]  # fmt: skip
    assert changed["agent_default"]["agent_program"] == "codex-app-server"
    assert changed["agent_default"]["set_by"] == account.id
    assert puts == [
        {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key", "model_id": None}
    ]
    tool.run(
        "wg", "agent-default", "set", "--wg", wg, "--program", "claude-code", "--family", "claude",
        "--access", "api_key", "--model", "m-1",
    )  # fmt: skip
    assert puts[-1]["model_id"] == "m-1"


def test_wrong_input_refusals_and_a_hub_with_the_feature_off(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    puts = _serve(hub, on=False)
    assert tool.run("wg", "agent-default", "show", "--wg", "x")[1]["error"] == "invalid_argument"
    # the set command names all three; argparse refuses a missing one before any request
    assert tool.run("wg", "agent-default", "set", "--wg", wg, "--program", "codex-app-server")[0] != 0
    refused = tool.run("wg", "agent-default", "show", "--wg", wg)[1]
    assert (refused["error"], refused.get("reason")) == ("hub_refused", "multi_agent_off")
    bad = tool.run(
        "wg", "agent-default", "set", "--wg", wg, "--program", "other", "--family", "claude", "--access", "api_key"
    )[1]
    assert bad["error"] == "hub_refused"
    assert len(puts) == 1


def test_the_function_refuses_a_partial_combination() -> None:
    from agent_platform import orgs  # noqa: PLC0415 - the function without the command line
    from agent_platform.errors import PlatformError  # noqa: PLC0415

    class Never:
        def call(self, *args: Any) -> Any:
            raise AssertionError("no request for a partial combination")

    wg = "0193002d-0000-7000-8000-000000000042"
    for named in ({"program": "a"}, {"model": "m"}, {"program": "a", "family": "b"}):
        with pytest.raises(PlatformError) as error:
            orgs.wg_agent_default(Never(), wg, **named)  # type: ignore[arg-type]
        assert error.value.code == "invalid_argument"
