"""The text of several notices of the platform that share one turn (ADR-5761).

The runner marks a registration ``shared`` (guest change ``NOTICES-ONE-TURN``) when its text is a notice that may share
a turn: nobody's instruction, and nothing that reads the answer of its turn. When such a notice is next for a session,
the shared ones directly behind it go with it as one text, so the session works through them in one turn instead of one
turn each. Nothing waits for company: only what waits already goes along, and any other prompt between two notices
parts them, so every prompt keeps its place.

* ``fit(waiting)`` - the notices ``(prompt_id, text)`` from the front that go together, always at least the first: at
  most ``MEMBERS`` with ``MAX_CHARS`` characters in all. A notice whose own text has a line of the form of ``PART``
  goes alone, so no text can pretend to be a further notice.
* ``text(texts)`` - one notice as it is, several behind ``HEAD``, each complete under its own ``PART`` line, in the
  order of their arrival.

Each notice stays a registration of its own: ``agent_guest.prompts`` accepts all of them together, each with its own
record, and ``agent_guest.delivery`` hands them over one by one when the common text could not be delivered.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

MEMBERS = 50
"""The most notices of one turn: their sender lines stay within ``mcp/objects.json#/$defs/speaker_context``."""
MAX_CHARS = 65_536
"""The most characters the notices of one turn have together; the rest follows in the next turn."""
HEAD = (
    "{count} notices of the platform waited for this session and arrive together. Each one below is complete and"
    " stands for itself: work through all of them, in this order."
)
PART = "Notice {index} of {count}:"
_PART_RE = re.compile(r"^\s*notice\s+\d+\s+of\s+\d+\s*:", re.IGNORECASE | re.MULTILINE)


def joinable(text: str) -> bool:
    """Whether a notice with this text may stand beside others (module docstring)."""
    return _PART_RE.search(text) is None


def fit(waiting: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """The notices of ``waiting`` that go together (module docstring)."""
    together = list(waiting[:1])
    if not together or not joinable(together[0][1]):
        return together
    length = len(together[0][1])
    for prompt_id, notice in waiting[1:MEMBERS]:
        length += len(notice)
        if length > MAX_CHARS or not joinable(notice):
            break
        together.append((prompt_id, notice))
    return together


def text(texts: Sequence[str]) -> str:
    """What the session gets for these notices (module docstring)."""
    if len(texts) == 1:
        return texts[0]
    count = len(texts)
    parts = (f"{PART.format(index=index, count=count)}\n{notice}" for index, notice in enumerate(texts, start=1))
    return "\n\n".join((HEAD.format(count=count), *parts))
