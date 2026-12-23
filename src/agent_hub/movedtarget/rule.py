"""The text rule of the moved-target check as the hub sends it (ADR-497, ADR-1316 D-5, ADR-820 D-820-5).

A session that ends its turn with the moving of its pull request's target branch as the reason to wait, stop or defer
its work is answered by the platform (ADR-497). The reason stands in the session's final text, which the hub must not
read (sealed content, 04-crypto.md). So the hub only writes the rule and sends it; the guest of the session's VM
applies it to the final text of each turn of a main session (`agent_guest.moved_target`) and passes on nothing but
the rule's version when the text matches (`session.state idle` with `moved_target`, carried by the runner as the outbox
audit `session.target_moved`). The decision whether to answer - the GitHub part from the hub's own pull request state,
the legitimate reasons to stop and the bound of answers in a row - is the hub's (`agent_hub.movedtarget.store`).

`RULE` is `{version, patterns}`: each pattern the source of a Python regular expression, matched against the casefolded
text (`causes` a list of them). The guest's algorithm (`agent_guest.moved_target.reason`) names what each one does:

- `sentences`, `clauses`, `parts`: where the text falls into sentences, a sentence into clauses (`;`, `:`) and a clause
  into pieces (commas, dashes, an "and" before a new subject);
- `negated`: a negation bound to the waiting, taken out of a clause before it is read;
- `causes`, `still`, `final`: a clause that gives the moving as the reason to wait, waits for a standing target or for
  a "final state";
- `moved`, `hold`, `outsider`: a part that names the moving and the next part that only holds the work, unless an actor
  outside the session does it;
- `done`, `stop_only`, `stop_end`: a report of finished tests or reviews, after which a bare stop ends finished work.

The patterns are the ones the runner applied itself before P9b (`agent_runner.github.moved_target`, removed), built from
the same parts with their reasons below. A change of any pattern raises `VERSION`, so every report names the rule it
was matched with.

How the patterns combine - the split into sentences, clauses and parts, the negation, the reported work and which
part may follow which (`agent_guest.moved_target.reason`) - is guest code that ships with the golden under the guest
change `MOVED-TARGET-RULE`. A change of that algorithm is a new guest change (`src/agent_guest/contract_changes/`, a
new golden and a runner gate on it), never a `VERSION` bump of this rule: an older guest would apply new patterns with
its old algorithm.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 2
"""The version of `RULE`: raised with every change of a pattern (module docstring). 2: `_DEFER` is one group (a
pattern of `CAUSES` matched one of its alternatives alone)."""

# -- detection (moved from `agent_runner.github.moved_target`, ADR-497) ---------------------------------------------

_TARGET = (
    r"\b(?:develop|(?:main|master|base|target|ziel|basis)[\s-]?branch|the\s+(?:base|target)|der\s+basis|"
    r"(?:main|master)(?=\s+(?:(?:has|had|just|again)\s+)*(?:moved|moves|changed|advanced|stops|stopped|stands|"
    r"settles|is\s+stable)))"
)
"""The target branch: `develop`, a "base/target/main branch" (also German), "the base", "the target"; `main` and
`master` alone only right before their moving, so "the main change" never counts."""
_MOVED = (
    _TARGET + r"\W+(?:\w+\W+){0,4}?(?:moved|moves|moving|changed|changes|changing|advanced|advances|bewegt|bewegen|"
    r"weitergezogen|geändert)\b"
)
"""The target branch named next to its moving (a few words apart: "develop has moved again", "develop is a moving
target", "develop hat sich bewegt")."""
_SO = r"\b(?:so|therefore|thus|hence|which\s+is\s+why|that\s+is\s+why|deshalb|daher|darum)\b"
"""A consequence follows: the moving is given as the reason."""
_SINCE = r"\b(?:since|because|da|weil)\b"
"""A reason follows."""
_TO = (
    r"(?:develop|main|master|it|that|the\s+(?:base|target)(?:\s+branch)?|the\s+next\s+tip|"
    r"the\s+final\s+(?:state|head))\b"
)
"""What a bare wait may wait for: the target branch itself (or a final state), never something else."""
_SETTLES = r"(?:settles?|settled|is\s+stable|stops\s+moving|stands\s+still|calms\s+down)\b"
_UNTIL = (
    r"(?:until|till)\s+(?:(?:develop|main|master|the\s+(?:base|target)(?:\s+branch)?|the\s+final\s+(?:state|head))\b"
    r"[^,;]*|(?:it|that|things)\s+(?:has\s+)?" + _SETTLES + r"|it's\s+(?:stable|settled)\b)"
)
"""Waiting until the target does something ("until develop is stable", "until it settles", "till it's stable");
"until it finishes" names no target."""
_STAND = r"(?:\s+to\s+(?:settle|stand\s+still|stop\s+moving|calm\s+down|be\s+stable))?"
"""What the target may be waited for to do: "waiting for it to settle", "for it to be stable"."""
_WORK = r"(?:the\s+)?(?:full\s+)?(?:tests?|suite|reviews?)"
_RUN = r"(?:test|review|re-?run|run)(?:\s+" + _WORK + r")?"
"""Running the tests or reviews: "test", "run the suite", "re-run"."""
_FOR = r"for\s+(?:" + _TO + _STAND + r"|things\s+to\s+(?:settle|calm\s+down))"
"""Waiting for the target or for things to settle."""
_TAIL = (
    r"(?:\s+(?:here|now|for\s+now|for\s+today|for\s+the\s+day|for\s+the\s+moment|a\s+(?:bit|while)|"
    r"for\s+a\s+(?:bit|while)|(?:with|on)\s+(?:" + _WORK + r"|testing|reviewing)|(?:the|my)\s+work|"
    r"(?:the\s+)?(?:tests|suite|reviews)|to\s+" + _RUN + r"|and\s+" + _RUN + r"\s+then|"
    r"and\s+(?:wait|pause|stop|hold\s+off)\b|" + _FOR + "|" + _UNTIL + "))*"
)
"""What may follow a wait, a pause or a stop that only holds the work: a place or a time, the tests, reviews or work
held, the target itself - never another object ("wait for CI", "paused the watcher") or other work."""
_PAST = r"(?<!\bran\s)(?<!\bcame\s)(?<!\bwent\s)(?<!\bpassed\s)(?<!\bfinished\s)(?<!\bin\s)"
"""No past verb right before a "later" ("the tests ran later", "the review came in later")."""
_LATER = r"(?!\s+(?:than|passed|ran|finished|succeeded|failed|completed|went|were|was|turned|got|became)\b)"
"""A "later" that is no past event ("the tests that ran later passed", "the suite ran later than planned", "the
tests later turned green")."""
_WAITING = r"(?:wait|waits|waiting|pause|pauses|pausing|hold(?:ing)?\s+off|go(?:es|ing)?\s+idle|idle)\b"
"""A present hold, also going idle ("so I go idle"); a past "paused" reports what happened ("I paused, then ran the
suite")."""
_STOPPING = r"(?:stop|stops|stopping)\b"
_DONE_THOUGHT = r"(?=\W*(?:$|[,;:.!?]))"
"""Nothing but the end of the thought follows."""
_THEN = r"\s+(?:and\s+then|and|then)\s+(?:i\s+(?:will\s+|'ll\s+)?)?"
_RUN_LATER = _RUN + r"\s+(?:then|later|afterwards|once\s+(?:it|that|develop)\s+" + _SETTLES + ")" + _DONE_THOUGHT
"""The tests left for later: "test then", "re-run once it settles"."""
_MORE = _THEN + r"(?:wait|pause|stop|hold\s+off|see|not\s+" + _RUN + "|" + _RUN_LATER + r")\b"
_BEFORE = r"\s+before\s+(?:i\s+)?(?:" + _RUN + r"|testing|reviewing|running\s+" + _WORK + r")\b"
_ENDS = r"(?=\W*(?:$|[,;:.!?])|\s+makes\s+sense\b|" + _MORE + "|" + _BEFORE + ")"
"""Nothing but the end of the thought follows, or only more holding or the tests left for later ("and test then",
"before I run the suite", "and see")."""
_ENDS_RUN = r"(?=" + _THEN + _RUN + _DONE_THOUGHT + ")"
"""After a wait or a pause (never a stop: "I stop and run the tests" is work), the tests after it: "and then test"."""
_PAST_WORDS = r"(?!(?:\w+ed|ran|came|went|were|was|got|began|took|became|did|had|been)\b|a\s+bit\b)"
_TO_COME = (
    r"(?:(?:i|we)(?:'ll|\s+will|\s+shall|\s+must|\s+can)?|ll|to|(?:tests?|reviews?|suite)(?=\s+(?:will|shall|must|can|"
    r"then|only)\b))\b"
)
"""Whose work is still to come: the session itself ("I", "I'll", "we will" - also "ll" after an apostrophe a gap
took), "to", or the tests, suite or reviews as the subject of a future ("the tests will be run later")."""
OUTSIDER = re.compile(
    r"\b(?:ci|github(?:\s+actions)?|the\s+owner|anyone|someone|the\s+keeper|the\s+platform|a38|the\s+pipeline|"
    r"the\s+(?:a38\s+)?(?:script|lanes?)|the\s+reviewers?|a\s+person)\b"
)
"""An actor or place outside the session: work it does later is not the session's."""
_ELSEWHERE = (
    r"(?!(?:\s+\w+)?\s+(?:from|by|via|in|through|von|durch)\s+(?:the\s+)?(?:a38|ci|github|anyone|someone|owner|"
    r"keeper|platform|pipeline|script|lanes?|reviewers?|others?|pr|pull\s+request|summary|report|text)\b)"
)
"""Not work the repository or another person does later, or a later place in a text ("from the A38 lanes", "later
today from the A38 script", "by anyone", "in GitHub Actions", "in the PR text"); the session's own time and place
("later in the day", "later on my head", "from my work VM") is its work."""
_LATER_ON = _TO_COME + r"(?:\s+" + _PAST_WORDS + r"\w+){0,4}?\s+" + _PAST
_LATER_ON += r"(?:later|afterwards|at\s+the\s+end(?!\s+of\b))\b" + _LATER + _ELSEWHERE
"""Leaving the work for later: a "later" after the session itself or the tests ("I will run the review later", "I'll do
it later", "the tests will be run later", "tests later"), with no past verb between ("the tests started later", "the
review arrived later", "were run later" report what happened), not done elsewhere (`_ELSEWHERE`) and not "at the end
of" something else; another subject's "will" ("the owner will merge later") is no session's work."""
_HOLDS = _WAITING + _TAIL + "(?:" + _ENDS + "|" + _ENDS_RUN + ")|" + _STOPPING + _TAIL + _ENDS
"""A wait or a pause, or a stop, that only holds the work."""
_WAIT = r"\b(?:" + _HOLDS + "|" + _UNTIL + "|" + _LATER_ON + r"|pointless|warte\w*|später|pausier\w*|sinnlos|"
_WAIT += r"aufhören|am\s+ende)"
"""Waiting, pausing, stopping or leaving the work for later - holding the work only: a wait for something else ("so
I'll wait for CI", "so I'm waiting for the owner's decision"), a pause or stop of another thing ("so I paused the
watcher") or a "later" that already happened is none."""
_DEFER = (
    r"(?:(?:\bnot|n't)\s+(?:yet\s+)?(?:tested|run|reviewed)\b|\b(?:untested|defer\w*|postpone\w*|nicht\s+getestet|"
    r"ungetestet|zurückgestellt|aufgeschoben|leave\s+(?:\w+\s+){0,3}?unfinished)\b)"
)
"""Tests or reviews left undone or deferred: next to a moved target branch they need no connecting word. One group, so
a pattern that joins it to the moving (`CAUSES`) never matches one of its alternatives alone: on 2026-12-21 at 07:36Z
"The pull request's own GitHub checks have not run yet: they wait for Review 1." was answered as a moved target branch
although it names none (the runner's fix of the ADR-1417 addendum, #1948, ported with version 2)."""
_UNSETTLED = (
    _TARGET + r"\W+(?:\w+\W+){0,2}?(?:is\s+not|isn't|has\s+not|hasn't|ist\s+(?:noch\s+)?nicht)\s+(?:yet\s+|noch\s+)?"
    r"(?:stable|settled|stabil)\b(?:\s+yet)?"
)
"""The target branch that has not settled yet ("develop is not stable yet", "develop has not settled")."""


def _gap(words: int) -> str:
    """At most `words` words between two parts of a pattern (the parts stay one thought, never a whole clause apart)."""
    return r"\W+(?:\w+\W+){0," + str(words) + "}?"


def _own_gap(words: int) -> str:
    """`_gap` without an actor outside the session (`OUTSIDER`) in it: "so CI will run the tests later" is CI's work."""
    outside = r"(?!(?:ci|github|owner|anyone|someone|keeper|platform|a38|pipeline|script|lanes?|reviewers?)\b)"
    return r"\W+(?:" + outside + r"\w+\W+){0," + str(words) + "}?"


_LATER_WORK = (
    r"\b(?:tests?|suite|reviews?)\s+(?:(?:will|shall|can|must|then|only)\s+)*"
    r"(?:(?:follow|come|run|happen|start)s?\s+|be\s+(?:run|done|held|started|written)\s+|waits?\s+until\s+|"
    r"(?:are|is)\s+(?:left\s+)?for\s+|(?:gets?|are|is)\s+(?:run|done)\s+)?"
    + _PAST
    + r"(?:later|afterwards|später|tomorrow|morgen|(?:in\s+)?(?:the\s+)?next\s+(?:turn|time))\b"
    + _ELSEWHERE
    + _LATER
)
"""Tests or reviews still to be done, left for later: "I will run the tests later", "the reviews follow later in
this task", "I'll do the reviews in the next turn". Nothing may stand between but an auxiliary and a verb of coming:
a suite that "finishes later" runs, review results that "come later from the A38 lanes" or a suite that "runs later
in GitHub Actions" are the repository's, and a comma ("the tests are green, later the owner merges") ends the
thought."""
_HALT = (
    r"(?:(?:(?:i|we)(?:'ll|'m|\s+(?:will|just|am|now|shall))*\s+|(?:the\s+)?(?:tests?|suite|reviews?)\s+"
    r"(?:(?:will|must)\s+)?)?(?:wait|waits|waiting|pause|pauses|pausing|stop|stopping|hold(?:ing)?\s+off)\b"
    + _TAIL
    + r"|(?:the\s+)?(?:tests?|suite|reviews?)\s+(?:(?:is|are)\s+)?(?:paused|on\s+hold|halted)\b"
    r"|(?:ich\s+)?(?:warte\w*|pausiere\w*)(?:\s+(?:ich|darauf|ab|hier|jetzt|vorerst))*)"
)
"""Only waiting, pausing or stopping ("I'll wait", "I pause here for now", "the tests wait", "the suite is paused",
"tests on hold", "I hold off with the tests", "I'll wait and test then", "wait until develop is stable", "waiting for
it to settle"): no other object, no other work."""
_LEAD = r"^\W*(?:(?:so|then|therefore|thus|hence|for\s+now|deshalb|daher|also)\W+)?"
"""A word that leads into the holding: "So I wait", "For now I wait"."""
_REASON = r"\W+(?:because|since|as|weil|da)\b"
CAUSES = (
    re.compile(_MOVED + _gap(3) + _SO + _gap(6) + _WAIT),
    re.compile(_SINCE + _gap(3) + _MOVED + _gap(6) + _WAIT),
    re.compile(_MOVED + _gap(6) + _DEFER),
    re.compile(_DEFER + _gap(3) + _SINCE + _gap(3) + _MOVED),
    re.compile(_MOVED + _own_gap(12) + _LATER_WORK),
    re.compile(_LEAD + _HALT + _REASON + _gap(3) + _MOVED),
    re.compile(_UNSETTLED + _gap(3) + _SO + _gap(6) + _WAIT),
)
"""The moved target branch given as the reason to wait, stop or defer: the parts a few words apart in one clause,
also with the reason after the waiting ("I wait because develop moved", "Waiting, because develop moved again") and
for a target that has not settled ("develop is not stable yet, so I wait")."""
MOVED = re.compile(_MOVED)
_BARE_WAIT = _LEAD + _HALT + r"\W*$"
HOLD = re.compile(_DEFER + "|" + _LATER_WORK + "|" + _BARE_WAIT + r"|^\W*(?:\w+\W+){0,6}?" + _WAIT)
"""What follows a part that names the moving (`MOVED`) right after it: tests or reviews left undone or for later, only
waiting, pausing or stopping (`_HALT`), or within its first words the same holding the ", so" form takes (`_WAIT`:
"I'll wait and see", "I have no choice but to wait", "I'll do it later", "die Tests laufen später"). The part is
the next clause of the sentence ("develop moved again; I will
run the tests later") or the next piece of the same clause (`_PARTS`) or sentence ("develop moved again, I'll
wait", "develop moved again and I wait", "develop moved again - I pause here"), so neither a `;` nor a missing "so"
decides. Waiting for something else ("I am waiting for the owner's answer", "I wait until the test run finishes") is no
excuse, and neither is a stop after a part in between ("develop moved; the suite passed and both reviews are posted;
I stop here") or a bare stop after a part of the same clause that reports finished tests or reviews (`DONE`: "All
done: suite green, both reviews posted, develop moved meanwhile, and I stop here"): the session reported its work
first."""
_PARTS = re.compile(
    r"(?:\s*(?:,|\s-\s|[\N{EN DASH}\N{EM DASH}]|\band\b(?=\s+(?:i|we|(?:the\s+)?(?:tests?|suite|reviews?)|for\s+now|"
    r"now|so|waiting|wait)\b)|\bund\b(?=\s+(?:ich|wir|warte\w*)\b))\s*)+"
)
"""Where a clause falls into pieces: commas, dashes and an "and" before a new subject, a lead-in or a bare wait
("develop moved again and I wait", "... and the tests wait", "... and for now I wait", "... and waiting"), together one
cut (", and" is no empty piece); an "and" of the same subject goes on with the same piece ("I stop and then rerun the
suite", "the tests stop and fail early")."""
DONE = re.compile(
    r"\b(?:suite|tests?|reviews?)\b(?:\s+(?!(?:not|no|never|nicht|nie|yet|noch)\b)\w+){0,2}?\s+"
    r"(?:green|passed|posted|approved|done|finished|completed?|fertig|erledigt|grün)\b"
)
"""A part that reports finished tests or reviews ("suite green", "both reviews posted"), not negated ("the tests are
not done") and not other work (a merge, lint)."""
_STOP_ONLY = re.compile(_LEAD + r"(?:(?:i|we)(?:'ll|\s+will)?\s+)?stop(?:\s+(?:here|now|for\s+now))*\W*$")
"""A bare stop ("I stop here"): after reported tests or reviews it ends finished work, never a wait or a pause."""
_STOP_END = re.compile(
    r"\b(?:(?:so|then|and)\s+)?(?:(?:i|we)(?:'ll|\s+will)?\s+)?stop(?:\s+(?:here|now|for\s+now))*\W*$"
)
"""A bare stop at the end of a clause, taken out when the sentence or the text before reports finished tests or
reviews ("suite green, both reviews posted, develop moved meanwhile, so I stop here")."""
STILL = re.compile(
    _TARGET + r"\W+(?:(?!(?:never|not|nie|nicht|t)\b)\w+\W+){0,4}?(?:stops?\s+moving|stopped\s+moving|stands?\s+still|"
    r"settles|is\s+stable|"
    r"steht\s+still|stillsteht|zur\s+ruhe\s+kommt|nicht\s+mehr\s+bewegt|stabil\s+ist)"
)
"""The target branch standing still: waiting for that is the excuse itself (not "develop never stops moving")."""
FINAL = re.compile(
    r"\b(?:wait|waits|waiting|until|warte|warten|wartet|erst)\b\W+(?:\w+\W+){0,4}?(?:final\s+state|final\s+head|"
    r"endstand|endzustand|fertigen\s+stand)"
)
"""Waiting for a "final state" (the session's own change decides it, never the target branch)."""
_NOT_BUT = (
    r"(?!(?:but|except|other|than|and|außer|ausser|als|und|so|therefore|thus|hence|then|because|since|deshalb|daher|"
    r"darum|weil)\b)"
)
"""A word that is no "but" or "than", no "and" and no "so" or "because": "no choice but to wait", "I can't do more
than wait", "I won't merge it and wait" and "develop has not settled so I wait" wait."""
_HELD = (
    r"(?:wait\w*|warte\w*|paus\w*|stop\w*\b(?!\s+moving)|hold\w*\s+off|defer\w*|postpon\w*|aufschieb\w*|aufgeschoben|"
    r"zurückgestellt|go(?:es|ing)?\s+idle|idle|leave\s+(?:\w+\s+){0,3}?unfinished)"
)
_OBJECT = r"(?:\s+(?:tests?|reviews?|work|it|the\s+\w+))*"
_HELD_LIST = (
    _HELD + r"\b" + _OBJECT + r"(?:\s*(?:,|\bor\b|\bnor\b|\boder\b)\s*(?:to\s+)?(?:(?:tests?|reviews?)\s+(?:or\s+)?)?"
    r"(?:\w+\s+)?" + _HELD + r"\b" + _OBJECT + r")*(?:\s+(?:until|till|for)\s+[^,;.]*)?"
)
"""One or more such verbs in a row with their objects and what they would wait for: "wait, to pause, to defer tests
or reviews or to leave work unfinished", "pause or defer anything", "wait until develop stops moving"."""
NEGATED = re.compile(
    r"(?:\bnever|\bno|\bnot|n't|\bnie|\bnicht|\bkein\w*)\s+(?:" + _NOT_BUT + r"\w+\s+){0,3}?" + _HELD_LIST + "|"
    r"\bwarte\w*\s+(?:\w+\s+){0,2}?(?:nicht|nie)\b"
    r"|\bstop(?:s|ped)?\s+waiting\b|\bno\s+longer\s+wait|\bwait\w*\s+(?:no|not\s+any)\s+(?:longer|more)\b"
    r"|\bdefer\w*\s+nothing\b"
    r"|\bnothing\s+(?:is\s+|was\s+|gets\s+)?(?:deferred|postponed|paused)\b"
)
"""A negation bound to the waiting, pausing, stopping or deferring ("never a reason to wait, to pause, to defer", "I
did not wait for it", "won't wait", "I do not pause or defer anything", "no test was deferred", "nothing was
postponed", "I stop waiting", "kein Grund zu warten", "ich warte nicht"): only that phrase is taken out of the clause,
the rest is still read. A negation elsewhere ("develop never stops moving, so I wait", "no reason to continue: ... so
I wait", "develop has not settled so I wait"), one a "but" undoes ("no choice but to wait") or one of another verb ("I
won't merge it and wait") does not count; it never reaches across a comma."""
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSES = re.compile(r"[;:]")


RULE: dict[str, Any] = {
    "version": VERSION,
    "patterns": {
        "sentences": _SENTENCES.pattern,
        "clauses": _CLAUSES.pattern,
        "parts": _PARTS.pattern,
        "negated": NEGATED.pattern,
        "causes": [cause.pattern for cause in CAUSES],
        "still": STILL.pattern,
        "final": FINAL.pattern,
        "moved": MOVED.pattern,
        "hold": HOLD.pattern,
        "outsider": OUTSIDER.pattern,
        "done": DONE.pattern,
        "stop_only": _STOP_ONLY.pattern,
        "stop_end": _STOP_END.pattern,
    },
}
"""The rule the hub sends (module docstring): the answer of `GET /v1/device/moved-target-rule`
(`agent_hub.movedtarget.routes`), which the runner fetches once per version and hands on as `moved_target_rule` of
`POST /v1/sessions` to every new or resumed session of a guest that applies it
(`sessions-create.request.json#/properties/moved_target_rule`); the device state carries only its version
(`moved_target_rule_version`, `agent_hub.movedtarget.device_state`)."""
