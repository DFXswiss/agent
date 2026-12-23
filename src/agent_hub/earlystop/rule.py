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
)
"""A negation bound to open work or a next step: only that phrase is taken out of the sentence."""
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
    r"\b(?:i(?:'ll|\s+will|\s+am\s+going\s+to|'m\s+going\s+to)|we(?:'ll|\s+will)|let\s+me)\s+(?:\w+\s+){0,2}?"
    r"(?:continue|proceed|resume|start|begin|follow\s+up|check\s+(?:back|again)|come\s+back|wait|look\s+into"
    r"|pick\s+(?:it|this|that)\s+up|finish|then|next)\b"
    r"|\bnext(?:\s+steps?)?\s*(?::|,|\bi\b|\bwe\b|\bis\b|\bwill\b)"
    r"|\b(?:once|when|after|as\s+soon\s+as)\b[^.;]{0,120}?\b(?:i(?:'ll|\s+will|\s+can)|we(?:'ll|\s+will))\b"
    r"|\bin\s+(?:the|my)\s+next\s+turn\b"
    r"|\bals\s+nächstes\b|\bich\s+werde\b|\bnächster\s+schritt\b|\bdanach\s+(?:werde|mache)\s+ich\b"
    r"|\bsobald\b[^.;]{0,120}?\b(?:werde\s+ich|mache\s+ich|kann\s+ich)\b"
)
"""An announced next step of the session itself: "I'll continue once ...", "next I will ...", "next step: ...", "let
me start ...", "once the run finished I will ...", "in the next turn" (also in German)."""
_OPEN = re.compile(
    r"\b(?:still\s+(?:open|missing|to\s+do|pending|left|outstanding)"
    r"|remaining\s+(?:work|steps?|points?|items?|tasks?|todos?)"
    r"|left\s+to\s+do|not\s+(?:yet\s+)?(?:done|finished|implemented|addressed|fixed|started)"
    r"|(?:is|are)\s+(?:still\s+)?(?:open|outstanding|unfinished)"
    r"|todo|to-do"
    r"|noch\s+(?:offen|zu\s+tun|nicht\s+(?:erledigt|fertig|umgesetzt|gemacht|begonnen))|fehlt\s+noch"
    r"|steht\s+noch\s+aus|offene\s+punkte)\b"
)
"""Work the text names as still open ("still open", "remaining steps", "not yet done", "TODO", "noch offen")."""
_PLATFORM = re.compile(r"^agent\.dfx\.swiss instruction from: the platform \(not a person\): ")
"""The start of the sender line of every prompt the platform writes itself (`agent_runner.prompts.speaker.PLATFORM`)."""
_ONLY = re.compile(
    r"\?$"
    r"|^(?:stop|halt|stopp|cancel|abbrechen|hör\s+auf)\b"
    r"|\b(?:only|just)\s+(?:answer|explain|describe|plan|list|tell|report|read|look|check|review|analy[sz]e|summari[sz]e)\b"
    r"|\b(?:answer|explain|plan|review|analy[sz]e)\s+only\b"
    r"|\b(?:do\s+not|don't)\s+(?:change|implement|commit|push|start|edit|modify|write\s+code|continue)\b"
    r"|\bno\s+(?:code\s+)?changes\b|\bmake\s+a\s+plan\b"
    r"|\bnur\s+(?:antworten|erklären|beschreiben|planen|auflisten|lesen|prüfen|analysieren|zusammenfassen|einen\s+plan)\b"
    r"|\bändere\s+nichts\b|\bkeine\s+änderungen?\b|\bnichts\s+(?:ändern|umsetzen|committen)\b"
    r"|\bnicht\s+(?:umsetzen|implementieren|ändern|committen|weitermachen)\b"
)
"""An instruction that asks only for an answer, a plan or a stop: it ends with a question mark, opens with a stop, or
asks to answer, explain, plan, review or read only, or not to change, implement or commit (also in German). An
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
