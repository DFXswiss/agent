"""`telegram ask` (ADR-993): the question block the hosted orchestrator writes into its answer, which the runner's
mirror shows in Telegram as a poll or as answer buttons. The command calls nobody: no hub, no pairing, also in session
mode."""

from __future__ import annotations

import json

import pytest

from agent_platform import connector, relay, telegramask
from agent_platform.errors import PlatformError
from agent_runner.telegram import questionform

from .conftest import Tool


def ask(tool: Tool, *argv: str, stdin: str = "", env: dict[str, str] | None = None) -> tuple[int, dict[str, object]]:
    return tool.run("telegram", "ask", *argv, stdin=stdin, env=env)


def test_a_short_question_becomes_a_poll_block(tool: Tool) -> None:
    code, answer = ask(tool, "--question", "Which database?", "--option", "PostgreSQL", "--option", "SQLite")
    assert code == 0
    assert answer["kind"] == "poll"
    assert answer["labels"] == ["PostgreSQL", "SQLite"]
    assert answer["note"] == telegramask.NOTE
    found = questionform.parse(str(answer["answer"]))
    assert found == (
        "",
        questionform.Question(
            "poll", "Which database?", ("PostgreSQL", "SQLite"), "Which database?", ("PostgreSQL", "SQLite")
        ),
    )


def test_the_question_from_stdin_and_buttons_on_request(tool: Tool) -> None:
    code, answer = ask(tool, "--question", "-", "--option", "Yes", "--option", "No", "--buttons", stdin="Merge\nnow?\n")
    assert code == 0
    found = questionform.parse(str(answer["answer"]))
    assert found is not None
    assert found[1].kind == "buttons"
    assert found[1].question == "Merge\nnow?"
    assert found[1].title == "Merge now?"


def test_more_than_ten_options_become_buttons(tool: Tool) -> None:
    options = [arg for number in range(12) for arg in ("--option", f"Option {number}")]
    code, answer = ask(tool, "--question", "Which one?", *options)
    assert code == 0
    assert answer["kind"] == "buttons"


def test_long_texts_go_above_the_block_with_numbered_labels(tool: Tool) -> None:
    question = "Q" * 400
    first, second = "A" * 150, "Short"
    code, answer = ask(tool, "--question", question, "--option", first, "--option", second)
    assert code == 0
    text = str(answer["answer"])
    found = questionform.parse(text)
    assert found is not None
    intro, block = found
    assert intro == f"{question}\n\n1. {first}\n2. {second}"
    assert block.title == telegramask.SHORT_TITLE
    assert block.labels[0].startswith("1. AAA")
    assert block.labels[0].endswith(telegramask.ELLIPSIS)
    assert questionform.units(block.labels[0]) <= questionform.LABEL_MAX
    assert block.labels[1] == "2. Short"
    assert block.options == (first, second)  # the answer that comes back names the option as written


def test_a_long_option_keeps_a_short_question_as_the_title(tool: Tool) -> None:
    code, answer = ask(tool, "--question", "Which?", "--option", "😀" * 60, "--option", "B")
    assert code == 0
    found = questionform.parse(str(answer["answer"]))
    assert found is not None
    assert found[1].title == "Which?"
    assert questionform.units(found[1].labels[0]) <= questionform.LABEL_MAX


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (["--question", " ", "--option", "a", "--option", "b"], "question_invalid"),
        (["--question", "q" * (questionform.QUESTION_MAX + 1), "--option", "a", "--option", "b"], "question_invalid"),
        (["--question", "q", "--option", "a"], "options_count"),
        (["--question", "q"], "options_count"),
        (["--question", "q", *[a for n in range(21) for a in ("--option", f"o{n}")]], "options_count"),
        (["--question", "q", "--option", "a", "--option", " "], "option_invalid"),
        (["--question", "q", "--option", "a", "--option", "x" * (questionform.OPTION_MAX + 1)], "option_invalid"),
        (["--question", "q", "--option", "Yes", "--option", "yes "], "options_not_distinct"),
    ],
)
def test_a_question_of_another_form_is_refused(tool: Tool, argv: list[str], reason: str) -> None:
    code, answer = ask(tool, *argv)
    assert code != 0
    assert answer["error"] == "invalid_argument"
    assert answer["reason"] == reason


@pytest.mark.parametrize(
    ("question", "options", "buttons"),
    [
        ("q", ["a", "b"], False),
        ("q", ["a", "b"], True),
        ("Q" * questionform.QUESTION_MAX, ["x" * questionform.OPTION_MAX, "y" * questionform.OPTION_MAX], False),
        ("😀" * 400, ["😀" * 200, "😁" * 200], False),
        ("Which\n\nline?", [f"Option\n{n}" for n in range(questionform.BUTTONS_MAX)], False),
        ("q" * 300, ["a" * 100, "b" * 100], False),
        ("q" * 301, ["a" * 101, "b"], True),
    ],
)
def test_every_block_it_builds_passes_the_runners_check(question: str, options: list[str], buttons: bool) -> None:
    """The command's own checks and labels give only blocks the runner's mirror shows (`questionform.checked`)."""
    found, _intro = telegramask.build(question, options, buttons)
    assert questionform.checked(found.body()) == found
    assert questionform.parse(questionform.encode(found)) == ("", found)


def test_a_refusal_names_its_reason() -> None:
    with pytest.raises(PlatformError) as refused:
        telegramask.build("q", ["a"])
    assert refused.value.fields["reason"] == "options_count"


def test_cut_never_splits_a_character() -> None:
    assert telegramask.cut("short", 10) == "short"
    assert telegramask.cut("😀" * 10, 5) == "😀😀…"
    assert telegramask.cut("ab cd ef", 6) == "ab cd…"


def test_the_orchestrator_may_run_it_in_session_mode(tool: Tool) -> None:
    """In session mode (the relay socket set, no network) the command is allowed and calls nobody."""
    assert not relay.refused_in_session(["telegram", "ask", "--question", "q", "--option", "a", "--option", "b"])
    assert not relay.refused_in_session(["telegram", "link"])  # the user's steps run for the user too (ADR-1528)
    assert relay.refused_in_session(["telegram-prompt"])  # the guest's own command stays the guest's
    assert ["telegram", "ask"] not in [list(item) for item in connector.REFUSED]
    code, answer = ask(
        tool, "--question", "q", "--option", "a", "--option", "b", env={relay.RELAY_ENV: "/nonexistent/orch.sock"}
    )
    assert code == 0, answer
    assert answer["kind"] == "poll"


def test_search_finds_it(tool: Tool) -> None:
    for query in ("telegram umfrage", "poll", "frage mit buttons"):
        code, answer = tool.run("search", query)
        assert code == 0
        commands = [item["command"] for item in answer["results"]]
        assert "telegram ask" in commands, (query, json.dumps(answer))
