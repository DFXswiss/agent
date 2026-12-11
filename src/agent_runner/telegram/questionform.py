"""The form of a question with fixed options that the hosted orchestrator asks its user over Telegram (ADR-993), shared
by the agent tool that writes it (`agent_platform.telegramask`, `agent-platform telegram ask`) and the runner's mirror
that shows it (`agent_runner.telegram.questions`). Only the standard library, so the tool imports it without the
runner's database modules.

The orchestrator gets no tool that sends to Telegram (ADR-706 section 8): it writes the question into its own answer as
one block, and the mirror, which sends that answer to the linked chats anyway, shows the block as a Telegram poll or as
answer buttons instead of as text. The block is a fenced code block with the info string `FENCE` holding one line of
JSON (`encode`); in the web chat it shows as that code block. Its fields:

- `v`: `VERSION`;
- `kind`: `POLL` (a native poll: non-anonymous, one answer) or `BUTTONS` (an inline keyboard, one button per option);
- `question` and `options`: the question and its options as the orchestrator wrote them (at most `QUESTION_MAX` and
  `OPTION_MAX` characters, `OPTIONS_MIN` to `BUTTONS_MAX` options, no two the same): the answer that comes back names
  them verbatim (`answer_text`);
- `title` and `labels`: what Telegram shows - the poll's question or the text above the buttons (at most `TITLE_MAX`
  UTF-16 code units, Telegram's bound of a poll question), and one label per option (at most `LABEL_MAX` units,
  Telegram's bound of a poll option; no two the same).

The tool decides the kind, the title and the labels; the runner only checks that the block has this form (`parse`) and
carries it out. A text with no such block, with more than one, or with one of another form is mirrored as written.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

FENCE = "telegram-question"
"""The info string of the block's fenced code block."""
VERSION = 1
POLL, BUTTONS = "poll", "buttons"
KINDS = frozenset({POLL, BUTTONS})
OPTIONS_MIN = 2
POLL_OPTIONS_MAX = 10
"""Telegram's bound of the options of a poll (`sendPoll`: 2-10 answer options); more go as buttons."""
BUTTONS_MAX = 20
"""The most options of one question: one button per row, so the keyboard stays readable on a phone."""
TITLE_MAX = 300
"""Telegram's bound of a poll question, in UTF-16 code units (`sendPoll`: 1-300 characters)."""
LABEL_MAX = 100
"""Telegram's bound of a poll option, in UTF-16 code units (`InputPollOption`: 1-100 characters); the same for a
button's label."""
QUESTION_MAX = 2000
"""The longest question the block carries (characters): the answer that comes back names it in full."""
OPTION_MAX = 500
"""The longest option the block carries (characters)."""
ANSWER_PREFIX = "[Answer to the orchestrator's question: "
"""The start of an answer (`answer_text`), as the reply context of ADR-706 section 12 names a replied-to message."""
_BLOCK_RE = re.compile(r"^```" + re.escape(FENCE) + r"[ \t]*\n(\{[^\n]*\})[ \t]*\n```[ \t]*$", re.MULTILINE)


def units(text: str) -> int:
    """The length of `text` in UTF-16 code units, as Telegram counts it (the same count as `telegram.client.units`)."""
    return len(text) + sum(1 for char in text if ord(char) > 0xFFFF)


@dataclass(frozen=True)
class Question:
    """A question of the block (module docstring)."""

    kind: str
    question: str
    options: tuple[str, ...]
    title: str
    labels: tuple[str, ...]

    def body(self) -> dict[str, object]:
        """The block's JSON object."""
        return {
            "v": VERSION,
            "kind": self.kind,
            "question": self.question,
            "options": list(self.options),
            "title": self.title,
            "labels": list(self.labels),
        }


def _text(value: object, most: int, counted: bool = False) -> bool:
    """A string that is not blank, at most `most` characters (`counted`: UTF-16 code units)."""
    if not isinstance(value, str) or not value.strip():
        return False
    return (units(value) if counted else len(value)) <= most


def _distinct(values: tuple[str, ...]) -> bool:
    return len({" ".join(value.split()).casefold() for value in values}) == len(values)


def checked(body: object) -> Question | None:
    """The question of a block's JSON object when it has the form of the module docstring, else None."""
    if not isinstance(body, dict) or set(body) != {"v", "kind", "question", "options", "title", "labels"}:
        return None
    options, labels, kind = body["options"], body["labels"], body["kind"]
    if body["v"] != VERSION or kind not in KINDS or not isinstance(options, list) or not isinstance(labels, list):
        return None
    most = POLL_OPTIONS_MAX if kind == POLL else BUTTONS_MAX
    if not OPTIONS_MIN <= len(options) <= most or len(labels) != len(options):
        return None
    if not _text(body["question"], QUESTION_MAX) or not _text(body["title"], TITLE_MAX, counted=True):
        return None
    if not all(_text(item, OPTION_MAX) for item in options) or not all(_text(i, LABEL_MAX, True) for i in labels):
        return None
    found = Question(kind, body["question"], tuple(options), body["title"], tuple(labels))
    return found if _distinct(found.options) and _distinct(found.labels) else None


def encode(question: Question) -> str:
    """The block of `question`: the fence, one line of JSON, the closing fence."""
    line = json.dumps(question.body(), ensure_ascii=False, separators=(",", ":"))
    return f"```{FENCE}\n{line}\n```"


def parse(text: str) -> tuple[str, Question] | None:
    """The text around the block and its question, when `text` holds exactly one block of the form of the module
    docstring; None otherwise (the text is then mirrored as written). The text around it keeps its order, without the
    block and without the blank space at its ends."""
    found = list(_BLOCK_RE.finditer(text))
    if len(found) != 1:
        return None
    try:
        body = json.loads(found[0].group(1))
    except (ValueError, RecursionError):
        return None
    question = checked(body)
    if question is None:
        return None
    rest = (text[: found[0].start()].rstrip() + "\n\n" + text[found[0].end() :].lstrip()).strip()
    return rest, question


def answer_text(question: str, option: str) -> str:
    """The prompt an answer becomes (ADR-993): the question in one line, as the reply context names a replied-to
    message (ADR-706 section 12), then the chosen option, both as the orchestrator wrote them."""
    return f"{ANSWER_PREFIX}{' '.join(question.split())}]\n\n{option}"


def plain(question: Question) -> str:
    """The question as written, with its options numbered: what a chat gets when Telegram refuses the poll or the
    buttons (`questions.send`), so the person can still answer in a text."""
    lines = [question.question, ""]
    lines += [f"{number}. {option}" for number, option in enumerate(question.options, start=1)]
    return "\n".join(lines)
