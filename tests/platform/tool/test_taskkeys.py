"""The keys of tasks in the agent tool (ADR-906 section 2; work package WM-03; `agent_platform.taskkeys`): the form of
a key and of a prefix, the key text of a row, the key beside the handle, the resolution of a key, and that every option
of the tool that names a task takes a key - walked over the whole parser, so a new option cannot be missed."""

from __future__ import annotations

import argparse
import re
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import taskkeys, work
from agent_platform.cli import build_parser
from agent_platform.errors import PlatformError

TOPIC = "0193a000-0000-7000-8000-000000000018"
OTHER = "0193a000-0000-7000-8000-000000000019"
TASK = "0193a000-0000-7000-8000-000000000041"
ORG = "0193a000-0000-7000-8000-000000000001"
NOT_A_TASK_OF_ITS_OWN: dict[str, str] = {
    "task capture id": "the ID a new task is given (a UUIDv7 chosen for it), no existing task",
    "task create id": "the ID a new task is given (a UUIDv7 chosen for it), no existing task",
    "wg settings fixed_task": "a pair owner/name=<task_id> of a repository and its fixed task, not a task alone",
}
"""Options whose text names a task but whose value is no task a key could name, with the reason."""
NAMES_A_TASK = re.compile(
    r"\btask(?:'s)? ID\b|<task_id>(?!:)|\bthe other task\b|\ba task that\b|^the task\b(?!')|\bthis task\b(?!')",
    re.IGNORECASE,
)
"""How the help of an option says that its value is a task (not a field of a task, such as "the task's model", nor
a path that holds a task ID, such as `<task_id>:attachments/...`)."""


def _walk(parser: argparse.ArgumentParser, path: tuple[str, ...]) -> list[tuple[tuple[str, ...], argparse.Action]]:
    found: list[tuple[tuple[str, ...], argparse.Action]] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                found += _walk(sub, (*path, name))
        elif action.option_strings:
            found.append((path, action))
    return found


def test_every_option_that_names_a_task_takes_a_key() -> None:
    """Every option whose dest is one of `TASK_OPTIONS` or whose help names a task (its ID, the other task, the task
    a value belongs to) is resolved by `accept`, or listed here with the reason why it names no existing task."""
    missing: list[str] = []
    handled: list[str] = []
    for path, action in _walk(build_parser(), ()):
        names = action.dest in taskkeys.TASK_OPTIONS or NAMES_A_TASK.search(action.help or "") is not None
        if not names:
            continue
        where = f"{' '.join(path)} {action.dest}"
        args = SimpleNamespace(command=path[0], **{f"{path[0]}_command": path[1] if len(path) > 1 else None})
        if action.dest in taskkeys.task_options(args):
            handled.append(where)
        elif where not in NOT_A_TASK_OF_ITS_OWN:
            missing.append(where)
    assert missing == []
    assert "task link to" in handled
    assert len([item for item in handled if item.endswith(" task")]) > 30


def test_accept_resolves_every_option_that_names_a_task(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, Any]] = []

    def resolve(_account: Any, text: str, org: Any) -> str:
        asked.append((text, org))
        return TASK

    monkeypatch.setattr(taskkeys, "resolve", resolve)
    args = argparse.Namespace(
        command="task", task_command="link", task="SEC-1", to="SEC-012", parent=None, org=ORG, kind="blocks"
    )
    taskkeys.accept(object(), args)  # type: ignore[arg-type]
    assert (args.task, args.to, args.parent) == (TASK, TASK, None)
    assert asked == [("SEC-1", ORG), ("SEC-012", ORG)]
    # `--to` of another command (a status of `task move`) is no task; a repeated option is resolved item by item
    moved = argparse.Namespace(command="task", task_command="move", task=TASK, to="SEC-2")
    taskkeys.accept(object(), moved)  # type: ignore[arg-type]
    assert moved.to == "SEC-2"
    many = argparse.Namespace(command="vault", vault_command="policy", task=["SEC-3", TASK])
    taskkeys.accept(object(), many)  # type: ignore[arg-type]
    assert many.task == [TASK, TASK]


@pytest.mark.parametrize(
    ("text", "taken"),
    [
        ("SEC-12", True),
        ("SEC-012", True),  # the grammar of ADR-906 section 6 takes leading zeros: the number 12
        ("A1-1", True),
        ("SEC-0", False),
        ("SEC-000", False),
        ("sec-1", False),
        ("1SEC-1", False),
        ("ABCDEFGHIJK-1", False),
        ("SEC-1000000000", False),  # one above the highest key number (999999999)
        ("SEC-999999999", True),
        ("SEC-0000999999999", True),
        ("SEC-9007199254740991", False),
        (TASK, False),
        (7, False),
    ],
)
def test_the_form_of_a_key(text: object, taken: bool) -> None:
    assert taskkeys.is_key(text) is taken


@pytest.mark.parametrize(
    ("body", "fits"),
    [
        ({"key": "SEC", "former_keys": ["OLD"]}, True),
        ({"key": "SEC"}, False),
        ({"key": "sec", "former_keys": []}, False),
        ({"key": "SEC", "former_keys": "OLD"}, False),
        ({"key": "SEC", "former_keys": ["old"]}, False),
        ({"key": "SEC", "former_keys": ["OLD", "OLD"]}, False),
        ({"key": "SEC", "former_keys": ["SEC"]}, False),
        ({"key": "SEC", "former_keys": [f"O{index}" for index in range(11)]}, False),
        ("SEC", False),
    ],
)
def test_a_prefix_body_that_does_not_fit_is_no_prefix(body: object, fits: bool) -> None:
    assert taskkeys.fits(body) is fits


def test_the_owners_and_the_key_text_of_a_row() -> None:
    bodies: dict[str, Any] = {
        TOPIC: {"key": "SEC", "former_keys": ["OLD"]},
        OTHER: {"key": "OLD", "former_keys": []},
        "locked": None,
    }
    assert taskkeys.owners(bodies) == {"SEC": [TOPIC], "OLD": [TOPIC, OTHER]}
    names = {TOPIC: "SEC"}
    assert taskkeys.key_text(names, {"key": {"topic_id": TOPIC, "number": 4}}) == "SEC-4"
    assert taskkeys.key_text(names, {"key": None}) is None
    assert taskkeys.key_text(names, {"key": {"topic_id": OTHER, "number": 4}}) is None
    assert taskkeys.key_text(names, {"key": {"topic_id": TOPIC, "number": "4"}}) is None
    assert taskkeys.key_text(names, {"key": {"topic_id": 7, "number": 4}}) is None


def test_the_key_beside_the_handle_reads_the_prefixes_once(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []

    def prefixes(_account: Any, org: str) -> dict[str, str]:
        reads.append(org)
        return {TOPIC: "SEC"}

    monkeypatch.setattr(taskkeys, "prefixes", prefixes)
    keys = taskkeys.Keys(object())  # type: ignore[arg-type]
    row = {"key": {"topic_id": TOPIC, "number": 2}}
    assert keys.of(ORG, {"task_id": TASK}) == {}  # a hub without work management: the object as before
    assert keys.of(ORG, {"key": None}) == {"key": None}
    assert keys.of(None, row) == {"key": None}
    assert (keys.of(ORG, row), keys.of(ORG, row)) == ({"key": "SEC-2"}, {"key": "SEC-2"})
    assert reads == [ORG]


class _Account:
    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.paths: list[str] = []

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": ORG}]}

    def call(self, method: str, path: str) -> Any:
        self.paths.append(path)
        answer = self.answers[path]
        if isinstance(answer, PlatformError):
            raise answer
        return answer


THIRD = "0193a000-0000-7000-8000-00000000001a"


def test_a_key_resolves_through_the_prefixes_and_the_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(work, "require", lambda _account: None)
    # OLD is TOPIC's prefix now and OTHER's former one: the current holder wins, OTHER is never asked
    bodies: dict[str, Any] = {TOPIC: {"key": "OLD", "former_keys": []}, OTHER: {"key": "SEC", "former_keys": ["OLD"]}}
    monkeypatch.setattr(taskkeys, "topic_keys", lambda _account, _org: bodies)
    first = f"/v1/orgs/{ORG}/topics/{TOPIC}/keys/12"
    second = f"/v1/orgs/{ORG}/topics/{OTHER}/keys/12"
    gone = PlatformError("hub_refused", hub_error="not_found")
    account = _Account({first: {"task_id": TASK}})
    assert taskkeys.resolve(account, "OLD-012") == TASK  # type: ignore[arg-type]
    assert account.paths == [first]
    # the current holder knows no task for the number: not found, the former holder is no fallback
    with pytest.raises(PlatformError) as unknown:
        taskkeys.resolve(_Account({first: gone, second: {"task_id": TASK}}), "OLD-12", ORG)  # type: ignore[arg-type]
    assert (unknown.value.code, unknown.value.fields.get("reason")) == ("not_found", "key_unknown")
    with pytest.raises(PlatformError) as malformed_answer:
        taskkeys.resolve(_Account({first: {"task_id": "x"}}), "OLD-12", ORG)  # type: ignore[arg-type]
    assert malformed_answer.value.fields.get("reason") == "key_unknown"
    # only a former holder: it resolves
    bodies[TOPIC] = {"key": "NEW", "former_keys": []}
    assert taskkeys.resolve(_Account({second: {"task_id": TASK}}), "OLD-12") == TASK  # type: ignore[arg-type]
    refusing = _Account({second: PlatformError("hub_refused", hub_error="forbidden")})
    with pytest.raises(PlatformError) as broken:
        taskkeys.resolve(refusing, "OLD-12")  # type: ignore[arg-type]
    assert broken.value.fields.get("hub_error") == "forbidden"
    with pytest.raises(PlatformError) as malformed:
        taskkeys.resolve(account, "SEC-0")  # type: ignore[arg-type]
    assert malformed.value.fields.get("reason") == "key_invalid"


@pytest.mark.parametrize(
    "bodies",
    [
        {TOPIC: {"key": "SEC", "former_keys": []}, OTHER: {"key": "SEC", "former_keys": []}},
        {TOPIC: {"key": "A", "former_keys": ["SEC"]}, OTHER: {"key": "B", "former_keys": ["SEC"]}},
    ],
    ids=["two_current", "two_former"],
)
def test_two_topics_that_hold_a_prefix_alike_are_named_never_guessed(
    monkeypatch: pytest.MonkeyPatch, bodies: dict[str, Any]
) -> None:
    monkeypatch.setattr(work, "require", lambda _account: None)
    monkeypatch.setattr(taskkeys, "topic_keys", lambda _account, _org: {**bodies, THIRD: None})
    account = _Account({})
    with pytest.raises(PlatformError) as ambiguous:
        taskkeys.resolve(account, "SEC-12")  # type: ignore[arg-type]
    assert (ambiguous.value.code, ambiguous.value.fields) == (
        "invalid_argument",
        {"reason": "key_ambiguous", "topics": sorted([TOPIC, OTHER])},
    )
    assert account.paths == []  # no hub request for a key that names no single topic


@pytest.mark.parametrize("text", ["SEC-" + "9" * 5000, "S" * 5000 + "-1", "SEC-" + "0" * 4999 + "1"])
def test_a_key_of_any_length_is_judged_without_a_failure(text: str) -> None:
    assert taskkeys.is_key(text) is False
    with pytest.raises(PlatformError) as refused:
        taskkeys.resolve(_Account({}), text)  # type: ignore[arg-type]
    assert refused.value.fields.get("reason") == "key_invalid"
