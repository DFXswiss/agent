"""`telegram messages` (ADR-4749 D12, ADR-5431 section 8): what the linked Telegram accounts wrote, for the person's
agent with full access.

The hub and the events are doubles of this test: the answers of the two routes the command asks, and the verified
prompts of the orchestrator's task as `tasks.open_verified` gives them. No message leaves this test, and the command
itself sends none.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import cli, lookup, tasks, telegrammessages
from agent_platform.errors import PlatformError
from agent_platform.missionclaim import PATH as ORCHESTRATION_PATH
from agent_platform.reader import Tail
from agent_platform.telegrammessages import telegram_messages
from agent_runner.crypto.ids import uuid7

ORCHESTRATOR_PATH = "/v1/me/orchestrator"
AT = "2027-01-02T08:00:00.000Z"


class World:
    """The hub as the command asks it and the prompts of the orchestrator's task, oldest first."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.task, self.wg, self.org, self.agent = uuid7(), uuid7(), uuid7(), uuid7()
        self.full: object = True
        self.orchestrator: object = {"task_id": self.task}
        self.refusal: PlatformError | None = None
        self.calls: list[str] = []
        self.reads: list[tuple[int, int | None]] = []
        self.prompts: list[dict[str, Any]] = []
        monkeypatch.setattr(telegrammessages, "task_row", lambda _account, _task: {"wg_id": self.wg})
        monkeypatch.setattr(telegrammessages, "find_org", lambda _account, _wg: self.org)
        monkeypatch.setattr(telegrammessages, "task_url", lambda _account, _org, task: f"https://hub.test/t/{task}")
        monkeypatch.setattr(telegrammessages, "newest_events", self.newest)
        monkeypatch.setattr(tasks, "open_verified", lambda _account, _org, _wg, item: item["opened"])

    def call(self, method: str, path: str, _body: object = None) -> dict[str, Any]:
        assert method == "GET"
        self.calls.append(path)
        if self.refusal is not None:
            raise self.refusal
        if path == ORCHESTRATION_PATH:
            return {"caller": None, "leads": [], "full_access": self.full}
        assert path == ORCHESTRATOR_PATH
        return {"orchestrator": self.orchestrator}

    def prompt(self, text: str, *, channel: str | None = "telegram", **more: Any) -> dict[str, Any]:
        seq = len(self.prompts) + 1
        body: dict[str, Any] = {"attachments": more.pop("attachments", []), "text": text}
        if channel is not None:
            body["channel"] = channel
        opened = {"id": uuid7(), "seq": seq, "kind": "prompt", "author": self.agent, "ts": AT, "task": self.task}
        opened.update({"session": None, "body": body}, **more)
        if opened.get("locked"):
            del opened["body"]
        self.prompts.append(opened)
        return opened

    def newest(
        self, _account: object, scope: str, query: dict[str, str], count: int, before: int | None = None
    ) -> Tail:
        assert (scope, query) == (self.wg, {"kinds": "prompt", "task": self.task})
        self.reads.append((count, before))
        below = [found for found in self.prompts if before is None or found["seq"] < before]
        page = below[-count:]
        older = len(below) > len(page)
        return Tail([{"scope_seq": found["seq"], "opened": found} for found in page], page[0]["seq"] if older else None)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


def test_an_agent_with_full_access_reads_what_the_linked_account_wrote(world: World) -> None:
    """End to end in the tool: the hub names full access and the orchestrator's task, the prompts of the channel are
    the messages, oldest first, with the names of their files; a prompt of the web is none of them."""
    first = world.prompt("Wie steht der Release?")
    world.prompt("a prompt written in the web", channel=None)
    second = world.prompt("", attachments=[{"name": "plan.pdf", "object": uuid7()}])
    answer = telegram_messages(world)  # type: ignore[arg-type]
    assert world.calls == [ORCHESTRATION_PATH, ORCHESTRATOR_PATH]
    assert answer == {
        "task_id": world.task,
        "url": f"https://hub.test/t/{world.task}",
        "messages": [
            {"id": first["id"], "seq": 1, "at": AT, "author": world.agent, "text": "Wie steht der Release?"}
            | {"attachments": []},
            {"id": second["id"], "seq": 3, "at": AT, "author": world.agent, "text": "", "attachments": ["plan.pdf"]},
        ],
        "next_before": None,
        "complete": True,
        "locked": 0,
    }


@pytest.mark.parametrize("named", [False, None, "true", 1])
def test_an_agent_without_full_access_reads_nothing(world: World, named: object) -> None:
    """An agent of a session, and one the hub proves no kind of: refused before the task is asked for or an event is
    read."""
    world.prompt("nur für den Agenten mit vollem Zugriff")
    world.full = named
    with pytest.raises(PlatformError) as refused:
        telegram_messages(world)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == ("hub_refused", "full_access_needed")
    assert (world.calls, world.reads) == ([ORCHESTRATION_PATH], [])


def test_a_revoked_agent_reads_nothing(world: World) -> None:
    """The hub refuses the signature of a revoked agent on the first request: nothing follows it."""
    world.prompt("nach dem Widerruf geschrieben")
    world.refusal = PlatformError("agent_revoked")
    with pytest.raises(PlatformError) as refused:
        telegram_messages(world)  # type: ignore[arg-type]
    assert refused.value.code == "agent_revoked"
    assert (world.calls, world.reads) == ([ORCHESTRATION_PATH], [])


def test_the_agent_of_another_person_reaches_only_its_own_persons_orchestrator(world: World) -> None:
    """No request names a user: both routes answer for the caller's own person, and a person without a hosted
    orchestrator has no messages to read."""
    world.prompt("an die andere Person")
    world.orchestrator = None
    with pytest.raises(PlatformError) as refused:
        telegram_messages(world)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == ("not_found", "no_orchestrator_task")
    assert (world.calls, world.reads) == ([ORCHESTRATION_PATH, ORCHESTRATOR_PATH], [])


def test_a_prompt_the_key_does_not_open_is_counted_and_never_shown(world: World) -> None:
    world.prompt("", locked=True)
    shown = world.prompt("lesbar")
    answer = telegram_messages(world)  # type: ignore[arg-type]
    assert ([found["id"] for found in answer["messages"]], answer["locked"]) == ([shown["id"]], 1)


def test_older_messages_follow_with_the_position_of_the_answer(world: World) -> None:
    for number in range(5):
        world.prompt(f"Nachricht {number}")
    newest = telegram_messages(world, 2)  # type: ignore[arg-type]
    assert [found["text"] for found in newest["messages"]] == ["Nachricht 3", "Nachricht 4"]
    assert (newest["next_before"], newest["complete"]) == (4, True)
    older = telegram_messages(world, 2, newest["next_before"])  # type: ignore[arg-type]
    assert [found["text"] for found in older["messages"]] == ["Nachricht 1", "Nachricht 2"]
    last = telegram_messages(world, 2, older["next_before"])  # type: ignore[arg-type]
    assert [found["text"] for found in last["messages"]] == ["Nachricht 0"]
    assert (last["next_before"], last["complete"]) == (None, True)


def test_a_chat_with_many_other_prompts_ends_incomplete_with_the_place_to_go_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(telegrammessages, "PAGE", 2)
    monkeypatch.setattr(telegrammessages, "PAGES", 2)
    wanted = world.prompt("ganz am Anfang")
    for _ in range(5):
        world.prompt("im Web geschrieben", channel=None)
    answer = telegram_messages(world, 1)  # type: ignore[arg-type]
    assert (answer["messages"], answer["complete"], answer["next_before"]) == ([], False, 3)
    assert world.reads == [(2, None), (2, 5)]
    rest = telegram_messages(world, 1, 3)  # type: ignore[arg-type]
    assert [found["id"] for found in rest["messages"]] == [wanted["id"]]


@pytest.mark.parametrize(("limit", "before"), [(0, None), (101, None), (5, 0), (5, -3)])
def test_a_limit_or_position_out_of_range_asks_nothing(world: World, limit: int, before: int | None) -> None:
    with pytest.raises(PlatformError) as refused:
        telegram_messages(world, limit, before)  # type: ignore[arg-type]
    assert (refused.value.code, world.calls) == ("invalid_argument", [])


def test_the_command_is_part_of_the_tool() -> None:
    parser = cli.build_parser()
    assert "telegram messages" in {entry.command for entry in lookup.entries(parser)}
    args = parser.parse_args(["telegram", "messages", "--limit", "5", "--before", "9"])
    assert (args.limit, args.before) == (5, 9)
