"""The current session rules for a conversation that began under other ones (ADR-3132).

Claude Code keeps the system prompt of a conversation in its transcript and ignores a new one on ``--resume``, so a
resumed or restored conversation works by the rules of the day it began. The session notice (``sessions.hand_notice``)
therefore hands the current rules over, once per change. "The rules" are ``RULES.md`` as the session reads it
with its operation types and the index of its topics (``harness.rules_text``), without the generated
context, the organization's skills and the personal rules.

The session's meta file keeps the key ``rules``:

* ``prompt``: the rules in the system prompt of the conversation, ``known``: the rules it was told last - each as one
  digest per section and one of their order (``digests``), null when unknown (a restore, a resume into a new sandbox,
  an old meta file, a hand-over that other rules cut short)
* only when one of the two differs from the rules of this start: ``current`` (their digests), ``parts`` (their text in
  the parts of a hook's context; empty above ``CORE_BYTES``), ``next``, the part to hand out next, null when none is,
  and ``out``, the part a hook answer carries right now: its ``mark`` and the time it was handed out (``at``)

``keys`` writes it at a start, ``take`` hands the next part out, ``told`` confirms that its hook answer went out,
``compacted`` starts over after a compaction, which can drop an earlier notice from the conversation while the old
system prompt stays. One part is out at a time, so parallel hooks keep the order, and a part nobody confirmed within
``OUT_SECONDS`` goes out again. ``known`` becomes ``current`` only with the last part. The rules are
stored with the session, so a hook answer never reads or renders the rules file.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Mapping
from typing import Any

from agent_guest import harness
from agent_guest.sandbox.settings import HOOK_TIMEOUT_SECONDS

KEY = "rules"
ORDER = "order"
"""The key of ``digests`` for the whole text; no heading is spelled like it, because each one begins with ``#``."""
OUT_SECONDS = float(HOOK_TIMEOUT_SECONDS)
"""How long a part waits for its confirmation: after that time Claude Code takes no answer of that hook any more."""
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
    """One digest per section of the rules by its heading (sections of the same heading share one) and, as ``ORDER``,
    one of all sections in their order: a section that only moved, also below another heading, is a change."""
    texts: dict[str, str] = {}
    whole = ""
    for heading, body in _sections(text):
        section = body.rstrip("\n") + "\n"
        texts[heading] = texts.get(heading, "") + section
        whole += section
    texts[ORDER] = whole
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
    unknown) or ``kept`` (what ``previous`` says; a hand-over of the same rules goes on where it stood). When a
    hand-over of other rules had begun, the conversation holds a piece of them that says it replaces its rules, so it
    gets the current ones whole, also when they are those it knew before."""
    current = digests(text)
    if start == "fresh":
        return {KEY: {"prompt": current, "known": current}}
    found = previous.get(KEY) if start == "kept" else None
    before = found if isinstance(found, dict) else {}
    prompt, known = before.get("prompt"), before.get("known")
    same = before.get("current") == current
    if not same and (before.get("next") or before.get("out")):
        known = None
    if prompt == known == current:
        return {KEY: {"prompt": prompt, "known": known}}
    if same:
        # a part that was out may have arrived, so only its hand-over makes certain what the conversation knows
        return {KEY: {**before, "known": None if before.get("out") else known, "out": None}}
    parts = _parts(text) if len(text.encode()) <= CORE_BYTES else []
    told = None if known == current else 0
    return {KEY: {"prompt": prompt, "known": known, "current": current, "parts": parts, "next": told, "out": None}}


def _outdated(known: Mapping[str, str] | None, current: Mapping[str, str]) -> str:
    """The notice of rules that are too long to be handed over: the sentence and, when they are known and fit, the
    headings of the sections that differ."""
    text = harness.NOTICE_PREFIX + OUTDATED_SENTENCE
    names: list[str] = []
    if known is not None:
        changed = [name for name in {**known, **current} if known.get(name) != current.get(name)]
        names = [name for name in changed if name not in ("", ORDER)]
    listed = "\n".join([CHANGED_HEADING, *(f"- {name.lstrip('# ')}" for name in names)])
    whole = f"{text}\n\n{listed}"
    return whole if names and len(whole) <= harness.NOTICE_CHARS else text


def take(meta: dict[str, Any], before: str | None, room: int | None = None) -> tuple[str | None, str | None]:
    """``before`` (the notice of the facts and skills, None for none) with the pending rules after it, and the mark that
    ``told`` confirms them with, None when none are in it. Without ``room`` it is an answer of a hook: the next part,
    when both fit ``harness.NOTICE_CHARS`` and no other part is out. With ``room`` (bytes) it goes in front of a prompt:
    all of the rules, when they fit. What does not fit stays pending for the next answer or prompt."""
    state = meta.get(KEY)
    index = state.get("next") if isinstance(state, dict) else None
    if not isinstance(state, dict) or index is None:
        return before, None
    out = state.get("out")
    if room is None and out is not None and 0 <= time.monotonic() - out["at"] < OUT_SECONDS:
        return before, None
    parts = state["parts"]
    if not parts:
        text = _outdated(state["known"], state["current"])
    elif room is None:
        text = f"{_head(index, len(parts))}\n\n{parts[index].strip()}"
    else:
        text = f"{_head(0, 1)}\n\n{''.join(parts).strip()}"
    joined = text if before is None else f"{before}\n\n{text}"
    if len(joined) > harness.NOTICE_CHARS if room is None else len(joined.encode()) > room:
        return before, None
    mark = secrets.token_hex(8)
    state["out"] = {"mark": mark, "at": time.monotonic(), "whole": room is not None}
    return joined, mark


def told(meta: dict[str, Any], mark: str) -> bool:
    """The answer or prompt with the rules of ``mark`` went out. Whether ``meta`` changed: a mark that is not out any
    more (its time passed and the part was handed out again, a compaction, a new start) confirms nothing."""
    state = meta.get(KEY)
    out = state.get("out") if isinstance(state, dict) else None
    if not isinstance(state, dict) or out is None or out["mark"] != mark:
        return False
    if not out["whole"] and state["next"] + 1 < len(state["parts"]):
        state.update(next=state["next"] + 1, out=None)
    else:
        state.update(known=state["current"], next=None, out=None)
    return True


def compacted(meta: dict[str, Any]) -> bool:
    """The conversation was compacted: it knows for certain only the rules of its system prompt. Whether ``meta``
    changed; a conversation whose system prompt holds the current rules needs nothing."""
    state = meta.get(KEY)
    if not isinstance(state, dict) or "current" not in state:
        return False
    state.update(known=state["prompt"], next=None if state["prompt"] == state["current"] else 0, out=None)
    return True
