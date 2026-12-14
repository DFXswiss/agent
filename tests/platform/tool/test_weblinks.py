"""The link of a task's page in the web client (`agent_platform.weblinks`): the one helper every result that names a
task uses, the hub's origin with `/o/<org>/t/<task>`; no link for an organization or task that is not known as text;
the next step of the commands that create or start a task tells the agent to give it."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import lookup, weblinks
from agent_platform.account import Account
from agent_platform.cli import build_parser

ORG = "0190f000-0000-7000-8000-000000000001"
TASK = "0190f000-0000-7000-8000-000000000002"


def account(origin: str) -> Account:
    return cast(Account, SimpleNamespace(origin=origin))


@pytest.mark.parametrize("origin", ["https://hub.example", "https://hub.example/"])
def test_the_link_is_the_task_page_at_the_hub_origin(origin: str) -> None:
    assert weblinks.task_url(account(origin), ORG, TASK) == f"https://hub.example/o/{ORG}/t/{TASK}"


def test_a_part_that_is_no_text_is_quoted_or_gives_no_link() -> None:
    hub = account("https://hub.example")
    assert weblinks.task_url(hub, "a/b", "c?d") == "https://hub.example/o/a%2Fb/t/c%3Fd"
    missing: list[tuple[Any, Any]] = [(None, TASK), (ORG, None), ("", TASK), (ORG, ""), (1, TASK), (ORG, 2)]
    for org, task in missing:
        assert weblinks.task_url(hub, org, task) is None, (org, task)


def test_linked_names_the_task_of_a_row_under_the_one_field() -> None:
    hub = account("https://hub.example")
    assert weblinks.FIELD == "url"
    assert weblinks.linked(hub, ORG, {"task_id": TASK}) == {"url": f"https://hub.example/o/{ORG}/t/{TASK}"}
    assert weblinks.linked(hub, ORG, {}) == {"url": None}


def test_the_guide_tells_an_agent_and_the_hosted_orchestrator_to_give_the_link() -> None:
    """The guide is served as `/agents.md` and read first by the hosted orchestrator: its answers give the link."""
    text = " ".join(lookup.guide("all")["guide"].split())
    for statement in (
        "Whenever you name a task to your user, give its `url` (the link of its page), never the bare task ID.",
        "Every answer you write to your user that names a task gives the task's link, the `url` of the tool's result",
        "never the bare task ID.",
        "and for answers that reach your user over Telegram.",
        "A handle (`#42`), a key or a title may stand next to the link, never instead of it.",
        "give this link, never the bare ID.",
    ):
        assert statement in text, statement
    short = " ".join(lookup.guide(None)["guide"].split())
    assert "never the bare task ID." in short


@pytest.mark.parametrize("command", ["task create", "task capture", "task start"])
def test_the_next_step_of_a_new_task_says_to_give_the_link(command: str) -> None:
    [hit] = [hit for hit in lookup.search(build_parser(), command)["results"] if hit["command"] == command]
    assert hit["next"].startswith("agent-platform task ")
    assert hit["next"].endswith(weblinks.REPORT)
    assert "never by the bare ID" in weblinks.REPORT
