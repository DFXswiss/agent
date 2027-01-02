"""The text of several notices of the platform that share one turn (ADR-5761).

The runner marks a registration ``shared`` (guest change ``NOTICES-ONE-TURN``) when its text is a notice that may share
a turn: nobody's instruction, and nothing that reads the answer of its turn. When such a notice is next for a session,
the shared ones directly behind it go with it as one text, so the session works through them in one turn instead of one
turn each. Nothing waits for company: only what waits already goes along, and any other prompt between two notices
parts them, so every prompt keeps its place.

* ``fit(waiting)`` - the notices ``(prompt_id, text)`` from the front that go together, always at least the first: at
  most ``MEMBERS``, whose common text has at most ``MAX_CHARS`` characters. A notice whose own text has a line of the
  form of ``PART``, also one written with other or invisible characters (``skills.fold``), goes alone, so no text can
  pretend to be a further notice.
* ``text(texts)`` - one notice as it is, several behind ``HEAD``, each complete under its own ``PART`` line, in the
  order of their arrival. The reference at the end of ``HEAD`` is the guest's proof that it wrote the text
  (``agent_guest.prompts.joined``): ``of`` stands for the notices, ``mac`` for the whole text.
* ``referred(text)`` - the reference a submitted text carries when it begins with ``HEAD``. The form alone says nothing:
  anybody can write it, and only ``agent_guest.prompts`` can tell whether the reference is the guest's own.
* ``split(text)`` - the notices of such a text again; no notice has a line of the form of ``PART`` (``fit``), so it
  parts where ``text`` joined.
* ``senders(lines)`` - the sender lines of these notices for the turn's hook context: that of one as it is, of several
  each different one once with the numbers of its notices.

Each notice stays a registration of its own: ``agent_guest.prompts`` accepts all of them together, each with its own
record, and ``agent_guest.delivery`` hands them over one by one when the common text could not be delivered.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from agent_guest import skills

MEMBERS = 50
"""The most notices of one turn: their sender lines stay within ``mcp/objects.json#/$defs/speaker_context``. Also the
most waiting prompts looked at for one turn, those that are withdrawn meanwhile included."""
MAX_CHARS = 65_536
"""The most characters the common text of one turn has, its own lines included; the rest follows in the next turn."""
HEAD = (
    "{count} notices of the platform waited for this session and arrive together. Each one below is complete and"
    " stands for itself: work through all of them, in this order. (Reference {of}-{mac}.)"
)
NO_OF = "0" * 12
NO_MAC = "0" * 20
"""What stands in ``HEAD`` for the two parts of the reference, hexadecimal and always this long, until they are known;
``mac`` is made over the text with this in its place."""
PART = "Notice {index} of {count}:"
SENDER = "{line} (This is the sender of notice {numbers} of {count}.)"
_PART_RE = re.compile(r" ?notice \d+ of \d+\b")
"""``PART`` as ``skills.fold`` leaves it at the start of a line."""
_BETWEEN_RE = re.compile(r"\n\nNotice \d+ of \d+:\n")
"""What stands before each notice of a common text: an empty line and ``PART``."""
_HEAD_RE = re.compile(
    r"\d+"
    + re.escape(HEAD.removeprefix("{count}").partition("{of}")[0])
    + rf"(?P<of>[0-9a-f]{{{len(NO_OF)}}})-(?P<mac>[0-9a-f]{{{len(NO_MAC)}}})\.\)(?=\n)"
)


def referred(text: str) -> tuple[str, str] | None:
    """``mac`` of the reference in the head line ``text`` begins with, and the text with ``NO_MAC`` in its place; None
    for a text that begins otherwise (module docstring)."""
    found = _HEAD_RE.match(text)
    if found is None:
        return None
    return found["mac"], text[: found.start("mac")] + NO_MAC + text[found.end("mac") :]


def joinable(text: str) -> bool:
    """Whether a notice with this text may stand beside others (module docstring)."""
    return not any(_PART_RE.match(skills.fold(line)) for line in text.splitlines())


def fit(waiting: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """The notices of ``waiting`` that go together (module docstring)."""
    together = list(waiting[:1])
    if not together or not joinable(together[0][1]):
        return together
    for prompt_id, notice in waiting[1:MEMBERS]:
        if not joinable(notice) or len(text([*(held for _id, held in together), notice])) > MAX_CHARS:
            break
        together.append((prompt_id, notice))
    return together


def text(texts: Sequence[str], of: str = NO_OF, mac: str = NO_MAC) -> str:
    """What the session gets for these notices, with this reference (module docstring)."""
    if len(texts) == 1:
        return texts[0]
    count = len(texts)
    parts = (f"{PART.format(index=index, count=count)}\n{notice}" for index, notice in enumerate(texts, start=1))
    return "\n\n".join((HEAD.format(count=count, of=of, mac=mac), *parts))


def split(text: str) -> list[str]:
    """The notices of a common text, in their order (module docstring)."""
    return _BETWEEN_RE.split(text)[1:]


def senders(lines: Sequence[str | None]) -> str | None:
    """The sender lines of these notices, None for one without a line (module docstring)."""
    numbers: dict[str, list[str]] = {}
    for index, line in enumerate(lines, start=1):
        if line is not None:
            numbers.setdefault(line, []).append(str(index))
    if len(lines) > 1:
        named = (SENDER.format(line=line, numbers=", ".join(of), count=len(lines)) for line, of in numbers.items())
        return "\n\n".join(named) or None
    return next(iter(numbers), None)
