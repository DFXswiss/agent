"""The guest applies the hub's moved-target rule to the final text of a turn (ADR-497, ADR-1316 D-5, ADR-820 D-820-5).

The final text of a session's turn is content the hub must not read. The hub writes the rule
(`agent_hub.movedtarget.rule.RULE`, `{version, patterns}`) and the runner hands it to the session with its start
(`sessions-create.request.json#/properties/moved_target_rule`, kept in the session's meta). At the end of a turn of a
main session (`Stop`, never `StopFailure`) the control process reads the turn's final text from the hook
(`last_assistant_message`) and applies the rule here (`matches`); the text never leaves the guest: the `session.state
idle` record names only the rule's version (`moved_target`) when the text gives the moving of the target branch as the
reason to wait, stop or defer. Everything else - whether the session's pull requests leave anything to do, whether it
stopped for a legitimate reason, how many answers it got in a row and the answer itself - the hub decides
(`agent_hub.movedtarget.store`).

`reason` is the algorithm the runner applied before P9b (`agent_runner.github.moved_target.reason`, removed), with
every pattern taken from the rule:

1. the text falls into sentences (`sentences`), each casefolded with its white space collapsed, into clauses
   (`clauses`), and a negation bound to the waiting (`negated`) is taken out of each clause;
2. a report of finished tests or reviews (`done`) in a sentence or before it makes a bare stop (`stop_only`,
   `stop_end`) the end of finished work;
3. a sentence matches when a clause gives the moving as the reason (`causes`), waits for a standing target (`still`) or
   for a final state (`final`), or when a part names the moving (`moved`) and the part right after it - the next piece
   of the clause (`parts`), the next clause or the first piece of the next sentence - only holds the work (`hold`),
   unless an actor outside the session does it (`outsider`).

A rule that is missing or that does not compile matches nothing: the guest reports no case, and the turn ends as any
other (`compiled`).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

FIELD = "moved_target_rule"
"""The field of the session's start request and meta that holds the hub's rule."""
TEXT_MAX = 32_768
"""The longest final text the rule is applied to (characters): a longer one is read from its end, where a turn's
closing words - and the reason it stops - stand."""
SENTENCE_MAX = 2_000
"""The longest sentence the rule is applied to (characters): a longer one is read from its end. Some patterns
(`negated` above all) take time that grows with the square of a sentence's length - 16,000 characters cost about
0.4 s, an unpunctuated 256 KiB text about 100 s - and the turn's end waits for the check; with both bounds a text is
matched in well under a second."""
NAMES = (
    "sentences",
    "clauses",
    "parts",
    "negated",
    "still",
    "final",
    "moved",
    "hold",
    "outsider",
    "done",
    "stop_only",
    "stop_end",
)
"""The single patterns of a rule; `causes` is a list of them."""


@dataclass(frozen=True)
class Compiled:
    """A rule of the hub, compiled."""

    version: int
    patterns: Mapping[str, re.Pattern[str]]
    causes: tuple[re.Pattern[str], ...]
    source: Mapping[str, Any]
    """The patterns as the rule named them: a cached rule is taken again only for exactly these."""


_CACHE: dict[int, Compiled] = {}
"""Compiled rules by version (the newest of each): a rule of one version is the same for every session."""


def _form(rule: object) -> tuple[int, Mapping[str, Any]] | None:
    """`(version, patterns)` of a rule of the form `{version, patterns}`: a positive version, every pattern of `NAMES`
    a text and `causes` a list of at least one text; None otherwise."""
    if not isinstance(rule, Mapping):
        return None
    version, patterns = rule.get("version"), rule.get("patterns")
    if type(version) is not int or version < 1 or not isinstance(patterns, Mapping):
        return None
    causes = patterns.get("causes")
    if not isinstance(causes, list) or not causes or not all(isinstance(item, str) for item in causes):
        return None
    if not all(isinstance(patterns.get(name), str) for name in NAMES):
        return None
    return version, patterns


def compiled(rule: object) -> Compiled | None:
    """The rule `{version, patterns}` compiled; None for a missing rule or one that does not have the form or does not
    compile (module docstring)."""
    form = _form(rule)
    if form is None:
        return None
    version, patterns = form
    found = _CACHE.get(version)
    if found is not None and found.source == patterns:
        return found
    causes = patterns["causes"]
    try:
        found = Compiled(
            version,
            {name: re.compile(str(patterns[name])) for name in NAMES},
            tuple(re.compile(item) for item in causes),
            dict(patterns),
        )
    except (re.error, RecursionError):
        return None
    _CACHE[version] = found
    return found


def _excuse(rule: Compiled, clause: str) -> bool:
    found = rule.patterns
    return bool(
        found["still"].search(clause)
        or found["final"].search(clause)
        or any(cause.search(clause) for cause in rule.causes)
    )


def _held(rule: Compiled, first: str, then: str, reported: bool) -> bool:
    """Whether `first` names the moving and `then`, right after it, only holds the work; a bare stop after finished
    tests or reviews reported earlier ends finished work."""
    found = rule.patterns
    if (reported and found["stop_only"].search(then)) or found["outsider"].search(then):
        return False
    return bool(found["moved"].search(first) and found["hold"].search(then))


def _held_in(rule: Compiled, parts: list[str], reported: bool) -> bool:
    return any(_held(rule, part, after, reported) for part, after in itertools.pairwise(parts))


def reason(rule: Compiled, text: str) -> str | None:
    """The first sentence of `text` that names a moved target branch as the reason to wait, stop or defer (module
    docstring, step 3), as written; None when there is none. Only `matches` passes on anything, and only the
    rule's version."""
    found = rule.patterns
    reported = False
    last, before = "", ""
    for raw in found["sentences"].split(text[-TEXT_MAX:]):
        sentence = " ".join(raw.split())[-SENTENCE_MAX:]
        clauses = [found["negated"].sub(" ", clause) for clause in found["clauses"].split(sentence.casefold())]
        reported = reported or any(found["done"].search(clause) for clause in clauses)
        if _held(rule, last, found["parts"].split(clauses[0])[0], reported):
            return f"{before} {sentence}"
        for index, clause in enumerate(clauses):
            following = clauses[index + 1] if index + 1 < len(clauses) else ""
            read = found["stop_end"].sub(" ", clause) if reported else clause
            if (
                _excuse(rule, read)
                or _held_in(rule, found["parts"].split(clause), reported)
                or _held(rule, clause, following, reported)
            ):
                return sentence
        last, before = found["parts"].split(clauses[-1])[-1], sentence
    return None


def matches(rule: object, text: object) -> int | None:
    """The version of the hub's `rule` when the final `text` of a turn names a moved target branch as the reason to
    wait (module docstring); None otherwise, also without a usable rule or text."""
    found = compiled(rule)
    if found is None or not isinstance(text, str) or not text.strip():
        return None
    return found.version if reason(found, text) is not None else None


def rule_of(meta: Mapping[str, Any]) -> object:
    """The rule kept in a session's meta (None for a session started without one)."""
    return meta.get(FIELD)
