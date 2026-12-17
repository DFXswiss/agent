"""`telegram ask`: a question with fixed options for the user's Telegram chat, as a poll or as answer buttons (ADR-993).

The hosted orchestrator has no tool that sends to Telegram (ADR-706 section 8): the mirror of the runner sends every
answer it writes to the user's linked chats. This command only builds the question block
(`agent_runner.telegram.questionform`) and checks it; it calls nobody and stores nothing, so it runs in session mode
too (it is not in `relay.SESSION_REFUSED`). The orchestrator writes the answer it returns (`answer`) verbatim as its
answer, or as its end: the web chat shows it as written, the mirror shows the block in Telegram as a poll or as
buttons, and the user's choice comes back as a prompt that names the question and the chosen option.

- `--question TEXT` (or `-` for stdin) and two to `questionform.BUTTONS_MAX` `--option TEXT`: not blank, at most
  `QUESTION_MAX` and `OPTION_MAX` characters, no two options the same (`invalid_argument` with the reason
  `question_invalid`, `options_count`, `option_invalid` or `options_not_distinct`).
- The kind: a poll for up to `POLL_OPTIONS_MAX` options (Telegram's bound), buttons for more or with `--buttons`.
- What Telegram shows: the question in one line when it fits Telegram's bound of a poll question (`TITLE_MAX` UTF-16
  code units), each option in one line when it fits the bound of a poll option (`LABEL_MAX`), as written. When one of
  them does not fit, the whole question and its options, numbered, go as a text before the block (`intro`), the poll's
  question is `SHORT_TITLE` when the question does not fit (else the question in one line) and every label is the
  option's number with the option cut to the bound (`"2. Use the second…"`), so every label stays unique and the full
  text is right above it.
"""

from __future__ import annotations

from typing import Any

from agent_platform.commands import Context, Tree, text_argument
from agent_platform.errors import PlatformError
from agent_runner.telegram import questionform
from agent_runner.telegram.questionform import (
    BUTTONS,
    BUTTONS_MAX,
    LABEL_MAX,
    OPTION_MAX,
    OPTIONS_MIN,
    POLL,
    POLL_OPTIONS_MAX,
    QUESTION_MAX,
    TITLE_MAX,
    Question,
    units,
)

SHORT_TITLE = "Please choose (the question is above) / Bitte wählen (die Frage steht oben)"
"""The poll's question when the question is too long for Telegram's bound: the full question is the text above it."""
ELLIPSIS = "…"
NOTE = (
    "Write `answer` verbatim as your answer, or as its end; nothing after the closing fence. The web chat shows it as "
    "written, Telegram as a poll or buttons. The user's choice comes back as a prompt that starts with "
    f"{questionform.ANSWER_PREFIX!r}; a typed reply is an ordinary prompt."
)


def _line(text: str) -> str:
    """`text` in one line: line breaks and runs of spaces made one space."""
    return " ".join(text.split())


def cut(text: str, most: int) -> str:
    """`text` cut to at most `most` UTF-16 code units, with `ELLIPSIS` when it was cut; never inside a character."""
    if units(text) <= most:
        return text
    budget, used, end = most - units(ELLIPSIS), 0, 0
    while used + units(text[end]) <= budget:  # ends within `text`: the whole text is longer than `most`
        used += units(text[end])
        end += 1
    return text[:end].rstrip() + ELLIPSIS


def build(question: str, options: list[str], buttons: bool = False) -> tuple[Question, str | None]:
    """The question block's question and the text before it (None: none) - module docstring."""
    if not question.strip() or len(question) > QUESTION_MAX:
        raise PlatformError("invalid_argument", reason="question_invalid")
    if not OPTIONS_MIN <= len(options) <= BUTTONS_MAX:
        raise PlatformError("invalid_argument", reason="options_count")
    if any(not option.strip() or len(option) > OPTION_MAX for option in options):
        raise PlatformError("invalid_argument", reason="option_invalid")
    if len({_line(option).casefold() for option in options}) != len(options):
        raise PlatformError("invalid_argument", reason="options_not_distinct")
    kind = BUTTONS if buttons or len(options) > POLL_OPTIONS_MAX else POLL
    title, labels = _line(question), [_line(option) for option in options]
    intro = None
    if units(title) > TITLE_MAX or any(units(label) > LABEL_MAX for label in labels):
        numbered = "\n".join(f"{number}. {option}" for number, option in enumerate(options, start=1))
        intro = f"{question.strip()}\n\n{numbered}"
        title = title if units(title) <= TITLE_MAX else SHORT_TITLE
        labels = [cut(f"{number}. {label}", LABEL_MAX) for number, label in enumerate(labels, start=1)]
    # the checks above and the labels' bounds give a block of the form the runner checks (`questionform.checked`, which
    # the tests apply to every block this command builds)
    found = Question(kind, question.strip(), tuple(option.strip() for option in options), title, tuple(labels))
    return found, intro


def ask(args: Any, context: Context) -> dict[str, Any]:
    question = text_argument(args, context, "question")
    found, intro = build(question, list(args.option or []), bool(args.buttons))
    block = questionform.encode(found)
    answer = block if intro is None else f"{intro}\n\n{block}"
    return {"answer": answer, "kind": found.kind, "labels": list(found.labels), "note": NOTE}


def register(tree: Tree) -> None:
    group = tree.group("telegram", "the own Telegram bot of the hosted orchestrator (ADR-706)")
    sub = tree.add(
        group,
        "ask",
        ask,
        "ask the user a question with fixed options as a Telegram poll or answer buttons: returns the answer text to "
        "write verbatim; the choice comes back as a prompt (sends nothing itself)",
        common=False,
        example="agent-platform telegram ask --question 'Which database?' --option PostgreSQL --option SQLite",
        words="telegram umfrage abstimmung frage auswahl optionen knöpfe buttons poll vote ask question choice options "
        "rückfrage entscheidung",
        then="write `answer` verbatim as your answer",
    )
    sub.add_argument("--question", required=True, help="the question (`-`: read it from stdin)")
    sub.add_argument(
        "--option",
        action="append",
        help=f"an option ({OPTIONS_MIN} to {BUTTONS_MAX}, repeat the flag; over {POLL_OPTIONS_MAX} become buttons)",
    )
    sub.add_argument("--buttons", action="store_true", help="answer buttons instead of a poll")
