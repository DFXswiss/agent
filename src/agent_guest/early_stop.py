"""The guest applies the hub's early-stop rule to the final text of a turn (pull request #2194, the owner's order of
2026-12-23; the pattern of `agent_guest.moved_target`, ADR-1316 D-5).

A main session works its task through: it ends its turn only when everything it can do itself is done. The final text
of a turn and the instruction of a person are content the hub must not read. The hub writes the rule
(`agent_hub.earlystop.rule.RULE`, `{version, closing_sentences, question_sentences, patterns}`) and the runner hands
it to a main session with its start (`sessions-create.request.json#/properties/early_stop_rule`, kept in the session's
meta). The control process applies
it twice, and nothing of either text leaves the guest:

1. when a prompt is accepted (`note_prompt`, through `agent_guest.turn_rules` from the first program's hook and from
   the piped programs' worker, which accepts its prompts itself): a prompt whose sender line is the
   platform's (`platform`) changes nothing; every other prompt - an instruction of a person, or text typed into the
   pane - sets the session's scope: `ONLY` when it asks only for an answer, a plan or a stop (`asks_only`), else
   `WORK`. That one word, never the text, is kept in the journal database (`guest_meta`, `_KEY`), so it lasts over a
   restart of the control process and a stop of the VM. It goes with the purge (`forget`), and with a start that
   restores a checkpoint or hands no rule (`started`): an instruction may have come where this guest did not see it;
2. at the end of a successful turn of a main session (`Stop`, never `StopFailure`, or a piped program's completed turn;
   `matched`, through `agent_guest.turn_rules`)
   whose scope is not `ONLY` - an unknown one is read as strictly as `WORK`, so no end goes unchecked for it: the cause
   of an early stop in the final text (`cause`) - the `session.state idle` record then
   names `early_stop {rule, cause}`, the rule's version and the kind, never the text. A turn end the moved-target rule
   matched names only that (`agent_guest.moved_target`): its own answer continues the session. A turn end the rule was
   applied to without a finding names the rule's version instead (`early_stop_checked`, `applied`, #4681), so the hub
   tells a turn that was checked from one nobody checked, and the scope it was read with (`early_stop_scope`, absent
   while it is unknown), so neither the answer to a mere question nor a turn of an unknown scope settles an earlier
   early stop.

`cause` reads the casefolded final text (its last `moved_target.TEXT_MAX` characters) without the lines that name
other work worth doing (`handed`, the hub's `OTHER_LINE`), split into
sentences (`sentences`, each at most `moved_target.SENTENCE_MAX` characters from its end); of its last
`closing_sentences` sentences (the hub's number in the rule), from the last one backwards, with a negation bound to open
work or a next step taken out (`negated`): a question (`question`, only in the last `question_sentences` sentences, the
hub's number too), an announced next step (`announced`) or work named as open (`open`) - the first found. The guest
holds no policy value of its own: only the physical bounds of what it reads (`moved_target.TEXT_MAX`,
`moved_target.SENTENCE_MAX`, `PROMPT_MAX`, `SENTENCES_MAX`). Everything else - whether the session waits for something
legitimate, is paused or stopped, where it stands in its task and how often it was continued - the hub decides
(`agent_hub.earlystop.store`).

A rule that is missing or that does not compile matches nothing: the guest reports no early stop, and the turn ends as
any other (`compiled`).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_guest import moved_target

FIELD = "early_stop_rule"
"""The field of the session's start request and meta that holds the hub's rule."""
NAMES = ("sentences", "handed", "negated", "question", "announced", "open", "platform", "only")
"""The patterns of a rule."""
CAUSES = ("question", "announced", "open")
"""The kinds of an early stop, in the order a sentence is read for them."""
SENTENCES_MAX = 16
"""The most closing sentences a rule may name (`closing_sentences`): a physical bound of the reading, not its policy;
the contract's maximum (`guest/objects.json#/$defs/early_stop_rule`)."""
COUNTS = ("closing_sentences", "question_sentences")
"""The numbers of a rule: how many closing sentences are read, and in how many of them a question counts."""
PROMPT_MAX = 32_768
"""The longest instruction the rule is applied to (characters): a longer one is read from its end."""
WORK, ONLY = "work", "only"
"""The scope of a session's last instruction of a person (`scope_of`)."""


@dataclass(frozen=True)
class Compiled:
    """A rule of the hub, compiled."""

    version: int
    patterns: Mapping[str, re.Pattern[str]]
    source: Mapping[str, Any]
    """The rule as the hub named it, without its version: a cached rule is taken again only for exactly this."""
    closing: int = 1
    """`closing_sentences` of the rule."""
    question: int = 1
    """`question_sentences` of the rule."""


_CACHE: dict[int, Compiled] = {}
"""Compiled rules by version (the newest of each): a rule of one version is the same for every session."""


def _form(rule: object) -> tuple[int, Mapping[str, Any], int, int] | None:
    """`(version, patterns, closing_sentences, question_sentences)` of a rule of the form of the contract: a positive
    version, every pattern of `NAMES` a text, `closing_sentences` from 1 to `SENTENCES_MAX` and `question_sentences`
    from 1 to it; None otherwise."""
    if not isinstance(rule, Mapping):
        return None
    version, patterns = rule.get("version"), rule.get("patterns")
    if type(version) is not int or version < 1 or not isinstance(patterns, Mapping):
        return None
    if not all(isinstance(patterns.get(name), str) for name in NAMES):
        return None
    closing, question = (rule.get(name) for name in COUNTS)
    if type(closing) is not int or type(question) is not int or not 1 <= question <= closing <= SENTENCES_MAX:
        return None
    return version, patterns, closing, question


def compiled(rule: object) -> Compiled | None:
    """The rule `{version, closing_sentences, question_sentences, patterns}` compiled; None for a missing rule or one
    that does not have the form or does not compile (module docstring)."""
    form = _form(rule)
    if form is None:
        return None
    version, patterns, closing, question = form
    source = {"patterns": dict(patterns), COUNTS[0]: closing, COUNTS[1]: question}
    found = _CACHE.get(version)
    if found is not None and found.source == source:
        return found
    try:
        found = Compiled(version, {name: re.compile(str(patterns[name])) for name in NAMES}, source, closing, question)
    except (re.error, RecursionError):
        return None
    _CACHE[version] = found
    return found


def cause(rule: Compiled, text: str) -> str | None:
    """The kind of the early stop the final `text` ends with (module docstring), None when it ends none."""
    found = rule.patterns
    folded = found["handed"].sub("\n", text[-moved_target.TEXT_MAX :].casefold())
    sentences = [" ".join(raw.split())[-moved_target.SENTENCE_MAX :] for raw in found["sentences"].split(folded)]
    tail = [sentence for sentence in sentences if sentence][-rule.closing :]
    for index, sentence in enumerate(reversed(tail)):
        read = found["negated"].sub(" ", sentence).strip()
        if index < rule.question and found["question"].search(read):
            return "question"
        for name in CAUSES[1:]:
            if found[name].search(read):
                return name
    return None


def asks_only(rule: Compiled, prompt: str) -> bool:
    """Whether the instruction `prompt` asks only for an answer, a plan or a stop (`only`, applied to the casefolded
    instruction with its white space collapsed; the caller normalises it as the prompt registry does,
    `agent_guest.prompts.normalise`)."""
    text = " ".join(prompt.casefold().split())[-PROMPT_MAX:]
    return rule.patterns["only"].search(text) is not None


def from_platform(rule: Compiled, speaker: str | None) -> bool:
    """Whether the sender line of an accepted prompt is the platform's (`platform`): a prompt of no person."""
    return speaker is not None and rule.patterns["platform"].match(speaker) is not None


def rule_of(meta: Mapping[str, Any]) -> object:
    """The rule kept in a session's meta (None for a session started without one)."""
    return meta.get(FIELD)


# -- the scope of a session's last instruction of a person (the journal database) -----------------------------------

_KEY = "early_stop_scope:"
"""The key of a session's scope in `guest_meta`, before its ID."""


def started(db: sqlite3.Connection, session_id: str, data: Mapping[str, Any]) -> None:
    """An accepted start of the session (the request `data`) keeps its scope, except one that restores a checkpoint or
    hands no rule (module docstring, step 1)."""
    if data.get("restore") is not None or data.get(FIELD) is None:
        forget(db, session_id)


def forget(db: sqlite3.Connection, session_id: str) -> None:
    """The session has no known scope any more."""
    db.execute("DELETE FROM guest_meta WHERE key = ?", (_KEY + session_id,))


def note_prompt(context: Any, rule: object, session_id: str, prompt: str | None, speaker: str | None) -> None:
    """An accepted prompt of the session (module docstring, step 1); nothing without a usable rule or for a prompt of
    the platform."""
    found = compiled(rule)
    if found is None or prompt is None or from_platform(found, speaker):
        return
    scope = ONLY if asks_only(found, prompt) else WORK
    with context.journal.transaction() as db:
        db.execute(
            "INSERT INTO guest_meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value"
            " WHERE guest_meta.value <> excluded.value",
            (_KEY + session_id, scope),
        )


def scope_of(context: Any, session_id: str) -> str | None:
    """The scope of the session's last instruction of a person; None when it is unknown (module docstring, step 1)."""
    with context.journal.transaction() as db:
        row = db.execute("SELECT value FROM guest_meta WHERE key = ?", (_KEY + session_id,)).fetchone()
    found = None if row is None else str(row[0])
    return found if found in (WORK, ONLY) else None


def matched(context: Any, rule: object, session_id: str, text: object) -> dict[str, Any] | None:
    """`{rule, cause}` when the final `text` of a turn of a main session ends early, unless the last instruction of a
    person asked only for an answer, a plan or a stop (module docstring, step 2); None otherwise, also without a usable
    rule or text."""
    found = compiled(rule)
    if found is None or not isinstance(text, str) or not text.strip():
        return None
    if scope_of(context, session_id) == ONLY:
        return None
    kind = cause(found, text)
    return None if kind is None else {"rule": found.version, "cause": kind}


def applied(context: Any, rule: object, session_id: str, text: object) -> tuple[int, str | None] | None:
    """The version of the rule and the scope of the turn (`WORK`, `ONLY`, None while it is unknown) when the rule was
    applied to the final `text` of the turn and found no early stop: the proof of this one turn that it did not end
    early (pull request #4681). None when an early stop was found, and whenever nothing was proven: no usable rule or
    no final text. An instruction that asked only for an answer, a plan or a stop is read by the rule as well, and no
    end of its turn is early. Such a turn proves nothing about work an earlier turn left open, and neither does one of
    an unknown scope, so the hub needs the scope (ADR-4681 section 7)."""
    found = compiled(rule)
    if found is None or not isinstance(text, str) or not text.strip():
        return None
    scope = scope_of(context, session_id)
    if scope != ONLY and cause(found, text) is not None:
        return None
    return found.version, scope


def proof(checked: tuple[int, str | None]) -> dict[str, Any]:
    """The fields of the `session.state idle` record for what `applied` found; no scope is named while it is unknown."""
    version, scope = checked
    return {"early_stop_checked": version, **({} if scope is None else {"early_stop_scope": scope})}
