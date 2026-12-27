"""The current session rules for a conversation that began under other ones (ADR-3132).

Claude Code keeps the system prompt of a conversation in its transcript and ignores a new one on ``--resume``, so a
resumed or restored conversation works by the rules of the day it began. The session notice (``sessions.take_notice``)
therefore hands the current rules over, once per change. "The rules" are ``RULES.md`` as the session reads it
(``harness.selected``), without the generated context, the organization's skills and the personal rules.

The session's meta file keeps the key ``rules``:

* ``prompt``: the rules in the system prompt of the conversation, ``known``: the rules it was told last - each as one
  digest per section (``digests``), null when unknown (a restore, a resume into a new sandbox, an old meta file)
* only when one of the two differs from the rules of this start: ``current`` (their digests), ``parts`` (their text in
  the parts of a hook's context; empty above ``CORE_BYTES``) and ``next``, the part to hand out next, null when none is

``keys`` writes it at a start, ``take`` hands the next part out, ``compacted`` starts over after a compaction, which can
drop an earlier notice from the conversation while the old system prompt stays. ``known`` becomes ``current`` only with
the last part. The rules are stored with the session, so a hook answer never reads or renders the rules file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from agent_guest import harness

KEY = "rules"
CORE_BYTES = 24_000
"""The most the rules of one role may take (ADR-2944 decision 1). Longer rules are never handed over whole."""
REPLACE_SENTENCE = (
    "These rules replace the rules in your instructions, whose session context, skills and personal rules stay;"
    " reference topics and operation entries you read earlier may be out of date, so read one again with"
    " `mcp__platform__get_reference` before you rely on it."
)
OUTDATED_SENTENCE = (
    "The rules in your instructions may be out of date, and so may reference topics and operation entries you read"
    " earlier, so read one again with `mcp__platform__get_reference` before you rely on it."
)
"""Instead of ``REPLACE_SENTENCE`` when the rules are too long to follow it."""
CHANGED_HEADING = "Sections of the rules that changed, are new or are gone since:"


def _sections(text: str) -> list[tuple[str, str]]:
    """``(heading line, text with it)`` of every section, in order; the texts joined are ``text``. What stands before
    the first heading has the heading ``""``, and a ``#`` line of a fenced block is none."""
    found = [("", "")]
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif line.startswith("#") and not fenced:
            found.append((line.strip(), ""))
        heading, body = found[-1]
        found[-1] = (heading, body + line)
    return [section for section in found if section[1]]


def digests(text: str) -> dict[str, str]:
    """One digest per section of the rules by its heading; sections of the same heading share one."""
    texts: dict[str, str] = {}
    for heading, body in _sections(text):
        texts[heading] = texts.get(heading, "") + body.rstrip("\n") + "\n"
    return {heading: hashlib.sha256(body.encode()).hexdigest()[:16] for heading, body in texts.items()}


def _head(index: int, count: int) -> str:
    if index:
        return f"{harness.NOTICE_PREFIX}Current rules of this session, part {index + 1} of {count}."
    more = f" This is part 1 of {count}; the rest follows with the next prompts and tool answers." if count > 1 else ""
    return f"{harness.NOTICE_PREFIX}{REPLACE_SENTENCE}{more}"


def _parts(text: str) -> list[str]:
    """``text`` in parts that fit a notice with their head: whole sections, a section that is longer than a part by
    its lines, a line that is longer by its characters."""
    size = harness.NOTICE_CHARS - len(_head(0, 99)) - 2
    pieces: list[str] = []
    for _, section in _sections(text):
        lines = [section] if len(section) <= size else section.splitlines(keepends=True)
        pieces += [line[start : start + size] for line in lines for start in range(0, len(line), size)]
    parts = [""]
    for piece in pieces:
        if len(parts[-1]) + len(piece) > size:
            parts.append("")
        parts[-1] += piece
    return parts


def keys(previous: Mapping[str, Any], text: str, *, start: str) -> dict[str, Any]:
    """The key ``rules`` of a session's new meta file for a start with the rules ``text``; ``start`` as in
    ``sessions.notice_keys``: ``fresh`` (the system prompt holds them), ``replaced`` (what the conversation knows is
    unknown) or ``kept`` (what ``previous`` says; a hand-over of the same rules goes on where it stood)."""
    current = digests(text)
    if start == "fresh":
        return {KEY: {"prompt": current, "known": current}}
    found = previous.get(KEY) if start == "kept" else None
    before = found if isinstance(found, dict) else {}
    prompt, known = before.get("prompt"), before.get("known")
    if prompt == known == current:
        return {KEY: {"prompt": prompt, "known": known}}
    if before.get("current") == current:
        return {KEY: before}
    parts = _parts(text) if len(text.encode()) <= CORE_BYTES else []
    told = None if known == current else 0
    return {KEY: {"prompt": prompt, "known": known, "current": current, "parts": parts, "next": told}}


def _outdated(known: Mapping[str, str] | None, current: Mapping[str, str]) -> str:
    """The notice of rules that are too long to be handed over: the sentence and, when they are known and fit, the
    headings of the sections that differ."""
    text = harness.NOTICE_PREFIX + OUTDATED_SENTENCE
    names = [] if known is None else [name for name in {**known, **current} if known.get(name) != current.get(name)]
    listed = "\n".join([CHANGED_HEADING, *(f"- {name.lstrip('# ')}" for name in names if name)])
    whole = f"{text}\n\n{listed}"
    return whole if any(names) and len(whole) <= harness.NOTICE_CHARS else text


def take(meta: dict[str, Any], told: str | None, room: int | None = None) -> str | None:
    """``told`` (the notice of the facts and skills, None for none) with the pending rules after it; ``meta`` then holds
    what is known. Without ``room`` it is an answer of a hook: the next part, when both fit ``harness.NOTICE_CHARS``.
    With ``room`` (bytes) it goes in front of a prompt: all of the rules, when they fit. What does not fit stays pending
    for the next answer or prompt."""
    state = meta.get(KEY)
    index = state.get("next") if isinstance(state, dict) else None
    if not isinstance(state, dict) or index is None:
        return told
    parts = state["parts"]
    if not parts:
        text = _outdated(state["known"], state["current"])
    elif room is None:
        text = f"{_head(index, len(parts))}\n\n{parts[index].strip()}"
    else:
        text = f"{_head(0, 1)}\n\n{''.join(parts).strip()}"
    joined = text if told is None else f"{told}\n\n{text}"
    if len(joined) > harness.NOTICE_CHARS if room is None else len(joined.encode()) > room:
        return told
    if room is None and index + 1 < len(parts):
        state["next"] = index + 1
    else:
        state.update(known=state["current"], next=None)
    return joined


def compacted(meta: dict[str, Any]) -> bool:
    """The conversation was compacted: it knows for certain only the rules of its system prompt. Whether ``meta``
    changed; a conversation whose system prompt holds the current rules needs nothing."""
    state = meta.get(KEY)
    if not isinstance(state, dict) or "current" not in state:
        return False
    state.update(known=state["prompt"], next=None if state["prompt"] == state["current"] else 0)
    return True
