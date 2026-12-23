"""The text rule of the early-stop check as the hub sends it (pull request #2194, the owner's order of 2026-12-23).

A main session works its task through: it ends its turn only when everything it can do itself is done, and names each
point only a person can do in one line of its own (`HANDED_LINE`). A session that ends its turn earlier - with a
question in plain text, an announced next step or known open work - is continued by the platform within a bound. The
reason stands in the session's final text, which the hub must not read (sealed content, 04-crypto.md), as for the
moved-target check (ADR-1316 D-5): the hub writes the rule and sends it; the guest of the session's VM applies it to the
final text of each turn of a main session (`agent_guest.early_stop`) and passes on nothing but the rule's version and
the kind of the early stop (`session.state idle` with `early_stop {rule, cause}`, carried by the runner as the outbox
audit `session.stopped_early`). Whether to continue - the legitimate reasons to stop, the session's place and the bound
- is the hub's decision (`agent_hub.earlystop.store`).

`RULE` is `{version, closing_sentences, question_sentences, patterns}`: each pattern the source of a Python regular
expression. The guest's algorithm (`agent_guest.early_stop`) names what each one does:

- `sentences`: where the casefolded final text falls into sentences;
- `handed`: a line that hands a point to a person in the form of `HANDED_LINE`, or names other work worth doing that the
  task does not ask for in the form of `OTHER_LINE`, taken out of the text before it is read: such a point is reported
  as the rules ask, never an early stop;
- `negated`: a negation bound to open work or a next step ("nothing is open", "no remaining steps", "I will not"), taken
  out of a sentence before it is read;
- `question`, `announced`, `open`: the three causes - a question to the reader in the closing sentences, an announced
  next step of the session itself, and work the text names as still open;
- `platform`: the sender line of a prompt the platform writes itself (`agent_runner.prompts.speaker.PLATFORM`), matched
  against the sender line the guest holds for an accepted prompt: such a prompt is no instruction of a person;
- `only`: an instruction of a person that asks only for an answer, a plan or a stop (casefolded, white space collapsed):
  the turns that follow it are never continued.

Beside the patterns the rule names how much of a final text is read (`CLOSING_SENTENCES`, `QUESTION_SENTENCES`): every
policy value of the check is the hub's, and the guest holds only physical bounds (the characters and sentences it reads
at most, `agent_guest.early_stop`), as the moved-target check's guest does (`agent_guest.moved_target.TEXT_MAX`).

A change of any pattern or number raises `VERSION`, so every report names the rule it was matched with. How the patterns
combine
(`agent_guest.early_stop.cause`, `agent_guest.early_stop.asks_only`) is guest code under the guest change
`WORK-THROUGH`; a change of that algorithm is a new guest change, never a `VERSION` bump of this rule.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 1
"""The version of `RULE`: raised with every change of a pattern or number (module docstring). It stays 1 with the
sentence counts added: no hub, runner or guest released any version of this rule yet (the moved-target rule raised its
version only for a change of a rule already sent, `agent_hub.movedtarget.rule.VERSION`)."""
VERSIONS = frozenset(range(1, VERSION + 1))
"""Every version of the rule this hub wrote, the current one and each earlier one: a report that names another one was
matched with no rule of the hub and is refused (`agent_hub.earlystop.outbox`)."""

HANDED_LINE = "Open for a person: <what> | <why only a person can do it> | <link or command>"
"""The one form of a line that names a point only a person can do (images/harness/RULES.md): `handed` takes such a line
out of the final text, so a turn that ends with it is no early stop."""

_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
OTHER_LINE = "Other work worth doing: <what>"
"""The form of a line that names other work worth doing, which the task does not ask for and the session names and does
not do (images/harness/RULES.md, "Who instructs you" and "Work your task through to the end" point 2): `handed` takes
such a line out as well, so naming it is no early stop and no continuation asks for it."""
_HANDED = re.compile(
    r"(?m)^[ \t>*+\-]*(?:open\s+for\s+a\s+person|offen\s+für\s+eine\s+person|other\s+work\s+worth\s+doing"
    r"|weitere\s+lohnende\s+arbeit)\s*:[^\n]*$"
)
"""A line in the form of `HANDED_LINE` or `OTHER_LINE` (also in German), after list marks or a quote mark."""
_NEGATED = re.compile(
    r"\b(?:nothing|none|no(?:\s+\w+){0,2}?|keine?\w*(?:\s+\w+){0,1}?|nichts)\s+"
    r"(?:(?:is|are|was|were|ist|sind|bleibt|bleiben|remains?)\s+)?(?:still\s+|left\s+|mehr\s+|noch\s+)?"
    r"(?:open|outstanding|pending|left|remaining|unfinished|to\s+do|offen|übrig|aus)\b"
    r"|\b(?:i|we)\s+(?:will|shall)\s+not\b|\b(?:i|we)\s+won't\b|\bwerde\s+ich\s+nicht\b|\bwerden\s+wir\s+nicht\b"
    r"|^[^:\u2013\u2014]{1,60}(?::|\s[-\u2013\u2014])\s*(?:none|nothing|nichts|keine[nrs]?|n/a|n\.a\.|[-\u2013\u2014]+)"
    r"\s*[.!]?$"
    r"|\boffene\s+punkte\s+gibt\s+es\s+(?:keine|nicht\s+mehr)\b"
    r"|\blet\s+me\s+know\s+if\s+(?:you\s+(?:have|need|run\s+into|see|notice|find|spot|hit|encounter"
    r"|want\s+(?:any|more|further)\s+(?:changes|details|information))|anything|there\s+(?:is|are))\b[^.!?]*[.!?]?"
    r"|\bfeel\s+free\s+to\b[^.!?]*[.!?]?"
    r"|\b(?:is\s+there\s+)?anything\s+else\s+(?:i\s+can\s+(?:help\s+(?:you\s+)?with|do\s+for\s+you)|you\s+need)\s*\?"
    r"|\b(?:gib|sag)\s+(?:mir\s+)?bescheid,?\s+(?:wenn|falls)\s+(?:du|ihr|sie)\s+(?:noch\s+)?"
    r"(?:fragen|etwas|hilfe|probleme|anmerkungen|wünsche|weitere\s+\w+)\b[^.!?]*[.!?]?"
    r"|\bmelde\s+dich,?\s+(?:gerne?\s+)?(?:(?:wenn|falls)\s+(?:du|ihr|sie|etwas|es)\b|bei\s+fragen\b)[^.!?]*[.!?]?"
    r"|\bkann\s+ich\s+(?:dir\s+|ihnen\s+|euch\s+)?(?:sonst\s+)?(?:noch\s+)?(?:bei\s+etwas\s+|etwas\s+)?helfen\s*\?"
)
"""What is taken out of a sentence before it is read, as no early stop: a negation bound to open work or a next step
("nothing is open", "no remaining steps", "I will not"); a status line whose value is none ("Remaining steps: none.",
"Next steps: -", "Offene Punkte: keine."); and a closing courtesy that asks the reader nothing about the task ("Let me
know if you have any questions.", "Feel free to ...", "Gib Bescheid, wenn du noch etwas brauchst.", "Melde dich, falls
...", "Anything else I can help with?"). A real question stays one: "Let me know which option you prefer.", "Let me
know if I should go on.", "Shall I continue?"."""
_QUESTION = re.compile(
    r"\?\s*$"
    r"|^(?:shall|should|may|can|could)\s+(?:i|we)\b"
    r"|\b(?:do\s+you\s+want|would\s+you\s+(?:like|prefer)|let\s+me\s+know\s+(?:if|whether|which|how|what)"
    r"|please\s+(?:confirm|decide|choose|tell\s+me)|which\s+(?:option|one|way)\s+(?:do|would|should)"
    r"|soll\s+ich|sollen\s+wir|möchtest\s+du|willst\s+du|wollen\s+sie|möchten\s+sie"
    r"|gib\s+(?:mir\s+)?bescheid|bitte\s+(?:bestätige|entscheide|wähle))\b"
)
"""A question to the reader: a sentence that ends with a question mark, one that opens with "shall I", "should we" and
the like, or a request to decide, confirm or answer (also in German)."""
_ANNOUNCED = re.compile(
    r"\b(?:i(?:'ll|\s+will|\s+am\s+going\s+to|'m\s+going\s+to)|we(?:'ll|\s+will|\s+are\s+going\s+to)|let\s+me)"
    r"\s+(?!(?:be|not|gladly|happily|know|summari[sz]e|recap|clarify|note|explain)\b)[a-z]"
    r"|\bnext(?:\s+steps?)?\s*(?::|,|\bi\b|\bwe\b|\bis\b|\bwill\b)"
    r"|\b(?:once|when|after|as\s+soon\s+as)\b[^.;]{0,120}?\b(?:i(?:'ll|\s+will|\s+can)|we(?:'ll|\s+will))\b"
    r"|\bin\s+(?:the|my)\s+next\s+turn\b"
    r"|\bals\s+nächstes\b|\bich\s+werde\b|\bwir\s+werden\b|\bnächster\s+schritt\b|\bdanach\s+(?:werde|mache)\s+ich\b"
    r"|\bsobald\b[^.;]{0,120}?\b(?:werde\s+ich|mache\s+ich|kann\s+ich)\b"
)
"""An announced next step of the session itself: an action it says it will take ("I will implement the migration",
"I'll continue once ...", "we are going to ...", "let me start ..."), "next I will ...", "next step: ...", "once the
run finished I will ...", "in the next turn" (also in German). Not "I'll be ...", "I will not ...", "I'll gladly ...",
"let me know ...", "let me summarize / recap / clarify / note / explain ...": no step of the task, but how the text
goes on."""
_OPEN = re.compile(
    r"\b(?:still\s+(?:open|missing|to\s+do|pending|left|outstanding)"
    r"|remaining\s+(?:work|steps?|points?|items?|tasks?|todos?)"
    r"|left\s+to\s+do|not\s+(?:yet\s+)?(?:done|finished|implemented|addressed|fixed|started)"
    r"|(?:is|are)\s+(?:still\s+)?(?:outstanding|unfinished)"
    r"|todo|to-do"
    r"|noch\s+(?:offen|zu\s+tun|nicht\s+(?:erledigt|fertig|umgesetzt|gemacht|begonnen))|fehlt\s+noch"
    r"|steht\s+noch\s+aus|offene\s+punkte)\b"
)
"""Work the text names as still to do ("still open", "remaining steps", "not yet done", "TODO", "noch offen"). A state
is no open work: "the pull request is open and ready for review" names where a thing stands, so "open" counts only with
"still" ("the timing test is still open")."""
_PLATFORM = re.compile(r"^agent\.dfx\.swiss instruction from: the platform \(not a person\): ")
"""The start of the sender line of every prompt the platform writes itself (`agent_runner.prompts.speaker.PLATFORM`)."""
_PART = r"(?!\s+(?:in|to|of|on|for|except|outside|apart\s+from|other\s+than|beyond|besides|but|else)\b)"
"""After a restriction of change: it names a part ("do not change anything in the tests", "no changes to the API",
"don't touch the code outside the parser", "fix the typo and do not change anything else"), so the instruction stays
one of work."""
_TEIL = r"(?!\s+(?:an|am|in|im|der|des|ausser|ausserhalb|bis\s+auf)\b)"
"""`_PART` in German ("ändere nichts an den Tests", "keine Änderungen an der API"; casefolded, so "außer" reads
"ausser")."""
_WORK_AFTER = (
    r"(?![^.;!?]*\b(?:and|then)\s+(?:then\s+)?"
    r"(?:implement|build|do|fix|write|execute|carry\s+out|apply|make|change|update|commit|push|open)\b)"
)
"""After a request for an answer, a review or a plan: work follows it in the same sentence ("make a plan and then
implement it", "just check the build and fix it"), so the instruction stays one of work."""
_DE_WORK_AFTER = (
    r"(?![^.;!?]*\b(?:und|dann|danach)\b[^.;!?]*"
    r"\b(?:umsetz\w*|setz\w*\s+(?:\w+\s+){0,3}?um|implementier\w*|bau\w*|beheb\w*|änder\w*|schreib\w*|fix\w*)\b)"
)
"""`_WORK_AFTER` in German ("mach einen Plan und setze ihn dann um", "prüfe nur den Build und behebe den Fehler")."""
_ONLY = re.compile(
    r"\?$"
    r"|^(?:(?:please|bitte)\s+)?(?:stop|halt|stopp|cancel|abbrechen|hör\s+(?:bitte\s+)?auf)\b"
    r"(?!\s+(?:the|a|an|this|that|these|those|my|our|its|den|die|das|der|dem|diesen|diese|dieses|einen|eine)\b)"
    r"|\b(?:only|just)\s+(?:answer|explain|describe|plan|list|tell|report|read|look|check|review|analy[sz]e|summari[sz]e)\b"
    f"{_WORK_AFTER}"
    r"|\b(?:answer|explain|plan|review|analy[sz]e)\s+only\b"
    f"{_WORK_AFTER}"
    r"|\b(?:do\s+not|don't)\s+(?:(?:change|modify|edit|touch)\s+(?:anything|any\s+(?:code|files?)|the\s+code(?:base)?)"
    r"|make\s+(?:any\s+)?changes|write\s+(?:any\s+)?code)\b"
    f"{_PART}"
    r"|\b(?:do\s+not|don't)\s+(?:implement\s+(?:anything|it|this|that|yet)|start\s+(?:anything|yet|the\s+work|coding)"
    r"|continue(?!\s+with\b))\b"
    r"|\bno\s+(?:code\s+)?changes\b"
    f"{_PART}"
    r"|\b(?:make|write|create|draft)\s+(?:me\s+)?(?:a|the)\s+plan\b"
    f"{_WORK_AFTER}"
    r"|\b(?:erstell|mach|schreib|entwirf)\w*\s+(?:mir\s+)?(?:(?:bitte|zuerst|erst|erstmal|einmal)\s+)*"
    r"(?:einen|den)\s+plan\b"
    f"{_DE_WORK_AFTER}"
    r"|\bnur\s+(?:antworten|erklären|beschreiben|planen|auflisten|lesen|prüfen|analysieren|zusammenfassen|einen\s+plan)\b"
    f"{_DE_WORK_AFTER}"
    r"|\b(?:erklär|beschreib|analysier|prüf|lies|plan)\w*\s+(?:mir\s+)?nur\b"
    f"{_DE_WORK_AFTER}"
    r"|\bändere\s+nichts\b"
    f"{_TEIL}"
    r"|\bkeine\s+änderungen?\b"
    f"{_TEIL}"
    r"|\bnichts\s+(?:ändern|umsetzen|committen)\b|\bnoch\s+nicht\s+(?:umsetzen|implementieren)\b"
    r"|\b(?:implementier\w*|bau\w*)\s+(?:es|das|ihn|sie|dies)\s+noch\s+nicht\b"
    r"|\bsetz\w*\s+(?:es|das|ihn|sie|dies)\s+noch\s+nicht\s+um\b"
    r"|\bnicht\s+weitermachen\b"
)
"""An instruction that asks only for an answer, a plan or a stop - a restriction of the whole task, never of a part of
it: it ends with a question mark; opens with a stop that names no object ("stop", "please stop now", "bitte hör auf",
not "stop the flaky job and fix it"); asks to answer, explain, plan, review or read only, and no work after it in the
same sentence (`_WORK_AFTER`); asks for a plan and nothing after it ("make a plan", "bitte erstelle zuerst einen Plan",
not "make a plan and then implement it"); or forbids all change or all work ("do not change anything", "don't
implement it yet", "setze es noch nicht um", "no code changes", "ändere nichts", also in German). A restriction of a
part ("fix the bug, but do not change anything in the tests", "no changes to the API", "ändere nichts an den Tests",
`_PART`, `_TEIL`) leaves the instruction one of work, and so does "don't continue with the refactor; fix the test". An
instruction phrased as a question ("can you fix it?") counts as one too: the session is then not continued, as before
the rule."""

CLOSING_SENTENCES = 4
"""The closing sentences of a final text the guest reads, from the last one backwards: where a turn says how it ends
(a policy value of the hub, sent in `RULE`; the guest holds only its physical bound, `agent_guest.early_stop`)."""
QUESTION_SENTENCES = 2
"""Of those, the closing sentences a question to the reader counts in: a question earlier in the text is one the text
goes on to answer."""

RULE: dict[str, Any] = {
    "version": VERSION,
    "closing_sentences": CLOSING_SENTENCES,
    "question_sentences": QUESTION_SENTENCES,
    "patterns": {
        "sentences": _SENTENCES.pattern,
        "handed": _HANDED.pattern,
        "negated": _NEGATED.pattern,
        "question": _QUESTION.pattern,
        "announced": _ANNOUNCED.pattern,
        "open": _OPEN.pattern,
        "platform": _PLATFORM.pattern,
        "only": _ONLY.pattern,
    },
}
"""The rule the hub sends (module docstring): the answer of `GET /v1/device/early-stop-rule`
(`agent_hub.earlystop.routes`), which the runner fetches once per version and hands on as `early_stop_rule` of
`POST /v1/sessions` to every new or resumed main session of a guest that applies it
(`sessions-create.request.json#/properties/early_stop_rule`); the device state carries only its version
(`early_stop_rule_version`, `agent_hub.earlystop.device_state`), and only while the switch `work_through` is on."""
