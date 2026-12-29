"""`session show` names the model binding of a session (ADR-791) against the hub double: the provider family and the
model the session runs for its whole lifetime, with a sentence; nothing while it is not bound, from an older hub or for
a malformed binding."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform.sessions import binding_of
from agent_runner.subscription_kinds import SUBSCRIPTIONS

from .conftest import Tool
from .fakes.sessions import add_session
from .fakes.sessions import state_of as sessions_of
from .hubfake import HubFake, User
from .seeding import default_wg, new_task

PLATFORM_MODEL = "deepseek/deepseek-v4.1-flash-1017"


def test_session_show_names_the_binding(tool: Tool, hub: HubFake, account: User) -> None:
    session = add_session(hub, new_task(tool, default_wg(hub, account)))
    row = sessions_of(hub).rows[session]
    row["binding"] = {"family": "openrouter", "model_id": PLATFORM_MODEL}
    code, shown = tool.run("session", "show", "--session", session)
    assert code == 0, shown
    assert shown["binding"] == {
        "family": "openrouter",
        "model_id": PLATFORM_MODEL,
        "text": f"{PLATFORM_MODEL} on DFX access over OpenRouter, for the whole session",
    }
    row["binding"] = {"family": "claude", "model_id": None}
    assert tool.run("session", "show", "--session", session)[1]["binding"]["text"] == (
        "the family's default model on Claude subscriptions and API keys, for the whole session"
    )
    for family, access in (
        ("openai", "ChatGPT subscriptions and OpenAI API keys"),
        ("google", "Google subscriptions and API keys"),
    ):
        row["binding"] = {"family": family, "model_id": "model-2"}
        assert tool.run("session", "show", "--session", session)[1]["binding"] == {
            "family": family,
            "model_id": "model-2",
            "text": f"model-2 on {access}, for the whole session",
        }
    # the name the hub sends with a model, of every provider alike
    for entry in SUBSCRIPTIONS:
        row["binding"] = {"family": entry.family, "model_id": "model-2", "model_label": "Model 2"}
        shown = tool.run("session", "show", "--session", session)[1]["binding"]
        assert (shown["model_id"], shown["text"].split(" on ")[0]) == ("model-2", "Model 2")
    del row["binding"]  # an older hub, or a session not bound yet
    assert tool.run("session", "show", "--session", session)[1]["binding"] is None


@pytest.mark.parametrize(
    "found",
    [None, "claude", {"family": "other", "model_id": None}, {"family": "claude", "model_id": 7}, {"model_id": None}],
)
def test_a_malformed_binding_is_none(found: Any) -> None:
    assert binding_of({"binding": found}) is None
