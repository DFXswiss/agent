"""The text rule of the early-stop check as the hub sends it (pull request #2194, the owner's order of 2026-12-23).

A main session works its task through: it hands nothing to a person and waits for none (ADR-2911 as amended by #3282),
so it ends its turn only when everything it can do itself is done, and reports what is technically impossible for it as
a plain sentence that asks nothing (`REPORT_LINE`). A session that ends its turn earlier - with a question in plain
text, an announced next step, known open work or a point it parks on a person - is continued by the platform within a
bound. The
reason stands in the session's final text, which the hub must not read (sealed content, 04-crypto.md), as for the
moved-target check (ADR-1316 D-5): the hub writes the rule and sends it; the guest of the session's VM applies it to the
final text of each turn of a main session (`agent_guest.early_stop`) and passes on nothing but the rule's version and
the kind of the early stop (`session.state idle` with `early_stop {rule, cause}`, carried by the runner as the outbox
audit `session.stopped_early`). Whether to continue - the legitimate reasons to stop, the session's place and the bound
- is the hub's decision (`agent_hub.earlystop.store`).

`RULE` is `{version, closing_sentences, question_sentences, patterns}`: each pattern the source of a Python regular
expression. The guest's algorithm (`agent_guest.early_stop`) names what each one does:

- `sentences`: where the casefolded final text falls into sentences;
- `handed`: a line that names other work worth doing that the task does not ask for in the form of `OTHER_LINE`, taken
  out of the text before it is read, unless it parks a point on a person (`_PARKED`): no form of a line hands a point to
  a person any more, so the pattern keeps its name only for the contract of the guest;
- `negated`: a negation bound to open work or a next step ("nothing is open", "no remaining steps", "I will not"), open
  work named as finished, a status line whose value is none and a closing courtesy, taken out of a sentence before it
  is read;
- `question`, `announced`, `open`: the three causes - a question to the reader in the closing sentences, an announced
  next step of the session itself, and work the text names as still open or parks on a person: a line "Open for a
  person", a choice between variants, a decision, approval or act it waits for (`_PARKED`);
- `platform`: the sender line of a prompt the platform writes itself (`agent_runner.prompts.speaker.PLATFORM`), matched
  against the sender line the guest holds for an accepted prompt: such a prompt is no instruction of a person;
- `only`: an instruction of a person that asks only for an answer, a plan or a stop (casefolded, white space collapsed),
  and has no clause that asks for work: the turns that follow it are never continued.

Beside the patterns the rule names how much of a final text is read (`CLOSING_SENTENCES`, `QUESTION_SENTENCES`): every
policy value of the check is the hub's, and the guest holds only physical bounds (the characters and sentences it reads
at most, `agent_guest.early_stop`), as the moved-target check's guest does (`agent_guest.moved_target.TEXT_MAX`).

Which way the detection leans. The rule reads phrases, not meaning, so it errs; the two errors are not equal:

- `only` is strict. Reading an instruction of work as answer-only silently switches the check off for that
  instruction, which is the standstill the owner's order removes, while reading an answer-only instruction as work
  costs at most two audited continuations (one after a turn that did nothing). So an instruction counts as
  answer-only only when it is that as a whole: no clause of it asks for work (`_WORK_CLAUSE`), whatever else it says,
  and it is one of six classes - (1) a question sentence that is no request for work, (2) a request or an imperative
  whose verb asks for an answer, (3) a stop that ends its clause, (4) only/just with answer, explain, plan, review or
  read, (5) a plan request, also in a request form, (6) a ban of all change or work; everything else is work. A
  question sentence counts as a request for
  work only in the listed request forms: "can/could/would/will you", "would you mind / do you mind / would you be able
  to", "kannst/könntest/würdest/magst du", a tag question after an imperative (tags: ok, okay, alright, please, bitte,
  ja), a work clause after "then/dann/danach/anschliessend", and a German verb in the second person with "du" or "ihr".
  That German verb counts only when it is no auxiliary, modal or verb of perception, opinion or need (`_DE_AUXILIARY`)
  and no verb that asks for an answer. A request form counts as work when any of its coordinated verbs asks for work.
  In German, where the verb comes last, a request with a verb that asks for an answer counts as work when "und",
  "sowie", "oder" or "aber" joins another part to it, before or after that verb, even when that part asks for an
  answer as well. A request form whose object is a plan ("can you make a plan?", "kannst du einen Plan machen?") asks
  for no work, also with an inflected verb ("would you mind making a plan?") and without a question mark ("kannst du
  einen Plan machen."). A plan request counts only where the plan ends after the word "plan" - a punctuation mark,
  the end, or a word such as "for", "to", "first", "zur" or "und" - so "plan" as the first part of a name of work
  ("create a plan validator") is work, and so is a plan request worded with another word after "plan". Outside a
  request form, a clause that opens with an imperative verb which is not in the narrow class (2) is work, unless
  only/just makes it class (4); so "describe", "show", "answer" and "clarify" open work there, also after a question
  ("why does the test fail? describe it.", answer-only before #2310), while inside a request form they still ask for
  none. Class (4) names exactly these verbs, "analyze" and "prüfen" counting as review: every other verb after
  only/just/nur ("just check the build", "nur auflisten") is work. Outside a request form, "or" and "oder" join a
  clause as "and" and "und" do ("explain the failure or fix it" is work), and an auxiliary ("do", "have", "hat") asks
  for no work only before a subject or a negation ("then do it" is work). A work clause that follows a condition
  without punctuation - "and if needed fix it", "If so merge it", "und falls nötig behebe ihn" - is not recognised;
  this leans to answer-only. A work clause that opens with a preposition or a time word - "and after that fix it",
  "and for now revert the commit", "und nach dem Merge behebe es" - is not recognised; this leans to answer-only, as
  before version 3. Inside a request form, a part joined with "and", "plus", "also", "or" or "but" counts as work
  unless it opens with a word that asks for none. So an answer request that joins two nouns, adjectives or verbs
  with one of the conjunctions (und, sowie, oder, aber; and, plus, also, or, but) is read as work - the cheap
  direction: "the difference between merge and rebase", "whether it fails or passes". A request for work worded as
  another kind of question (for example in the third person or the passive: "Is someone going to fix this?", "Wird
  das noch behoben?", "Should this be fixed?") is read as a question, so its turn is not continued. This is one of the
  places where the rule leans to answer-only, because every question would otherwise count as work; another is a
  work clause after a condition or a preposition or time word (above). The third is an imperative of class (2): only
  "explain", "erklär", "erkläre", "erklärt", "erklären" and "tell me/us" or "sag mir/uns" before a question word (why,
  which, what, how, whether, if; warum, weshalb, welche…, was, wie, ob) open one. A noun or adjective of these stems
  ("Erklärung", "erklärende Kommentare"), a compound ("Explain-Plan") and the database command "explain analyze" are
  work, as are "answer", "clarify" and "tell me when", while such an imperative that names a document to write
  ("explain the flag in the README") is still read as an answer. Inside a request form every German answer verb counts
  only in its verb forms (`_DE_ANSWER`), never as a noun, an adjective or a compound that begins with its stem: "Kannst
  du den Vorschlag umsetzen?" is work. A separable verb with its particle before it counts only in the infinitive
  ("zusammenfassen", "vorschlagen"), as its other joined forms stand only at the end of a subordinate clause: "Kannst
  du umsetzen, was du vorschlägst?" is work. Every remaining form still counts in a subordinate clause:
  "Kannst du umsetzen, was du beschreibst?" and "Kannst du den Fix so bauen, wie wir es vorschlagen?" read as
  answer-only.
- The three causes keep their precision and do not chase every phrasing: a cause is named only for the classes of
  phrases listed with `question`, `announced` and `open`, a finished statement of the same words is taken out first
  (`negated`), and any other wording is no early stop. A missed early stop leaves the session as before the rule; a
  wrong one costs at most the bound's continuations.

A change of any pattern or number raises `VERSION`, so every report names the rule it was matched with. How the patterns
combine
(`agent_guest.early_stop.cause`, `agent_guest.early_stop.asks_only`) is guest code under the guest change
`WORK-THROUGH`; a change of that algorithm is a new guest change, never a `VERSION` bump of this rule.
"""

from __future__ import annotations

import re
from typing import Any

VERSION = 8
"""The version of `RULE`: raised with every change of a pattern or number (module docstring). 2 since #2310 (Review 2
of #2194, findings 4 to 6): a released hub may have sent version 1 while the switch `work_through` was on, and a rule
already sent changes only with its version (as `agent_hub.movedtarget.rule.VERSION`). 3 since #2335 (the first review
of #2310's merged head): a hub built after #2310 may have sent version 2, and a runner fetches the rule only for a
version it does not hold (`agent_runner.rules.early_stop.take`), so changed patterns under the number 2 would never
reach it and a report naming 2 would not say which patterns matched. 4 since #2454 (German answer verbs only as verb
forms in a request form): #2335 is merged, so a hub built from it may have sent version 3, for the same reason. 5 since
#3282: a line "Open for a person: ..." is an early stop, no longer taken out unread. 6 since #3561, for the same reason:
a report excuses no review or approval of the session's own work beside its protection, and "the change now needs a
person's approval" is a park. 7 since the follow-up of #3561, for the same reason: "the branch" is no such change,
since a protection of it is what the session set up, and neither is "the test deployment" a test. 8 since #3587, for the
same reason: "the branch now awaits a person's decision" is a park, and so is a site a person must review."""
VERSIONS = frozenset(range(1, VERSION + 1))
"""Every version of the rule this hub wrote, the current one and each earlier one: a report that names another one was
matched with no rule of the hub and is refused (`agent_hub.earlystop.outbox`)."""

REPORT_LINE = "I did not <what>, because <why>."
"""The one way a session names what is technically impossible for it, such as a merge into `main` or a passkey: a report
in one plain sentence (images/harness/RULES.md). It asks nothing, names no step for a person and nothing waits for it,
so it matches no cause."""

_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")
OTHER_LINE = "Other work worth doing: <what>"
"""The form of a line that names other work worth doing, which the task does not ask for and the session names and does
not do (images/harness/RULES.md, "Work your task through to the end"): `handed` takes
such a line out as well, so naming it is no early stop and no continuation asks for it."""
_ADDRESSED = (
    r"(?:^[\s>*+\-_]*(?:\d+[.)]\s*)?|(?<=[:;,|(\u2013\u2014])\s*[*_]*|\b(?:please|bitte|either|entweder)\s+"
    r"|(?<!only\s)\b(?:you|the\s+owner|a\s+person)\s+(?:now\s+)?(?:must|should|may|need\s+to|needs\s+to|have\s+to|has\s+to)\s+)"
)
"""Before a verb of choosing, what makes it a request to the reader: the start of the sentence or a clause, a "please",
or the reader, the owner or a person as who must choose. What a product lets its users choose is none ("the parser now
lets you select 1 or more rows", "users can pick one of the models", "added a select option to the form")."""
_ACTS = r"(?:decide|choose|confirm|approve|merge|release|deploy|publish|review|grant|log\s+in|sign\s+in)"
_ACTS_DE = (
    r"(?:entscheiden|wählen|bestätigen|freigeben|genehmigen|mergen|releasen|deployen|veröffentlichen|prüfen|anmelden)"
)
"""The acts a text parks on a person it names as who must do them ("you need to merge #12", "das musst du
entscheiden")."""
_DE_WORDS = r"(?:(?!nicht\b|nie\b|kein)\w+\s+){1,4}?"
"""Between a German verb of waiting or needing and what it waits for: one to four words, none of them a negation ("jetzt
warte ich auf deine Freigabe", "damit wartet der Pull Request auf dich")."""
_OWN_START = (
    r"^(?:[-*+>]\s+)*"
    r"(?:i\s+(?:did\s+not|didn['\u2019]t|could\s+not|couldn['\u2019]t)\b(?:(?!\bbecause\b).)*\bbecause\s+)?"
)
_OWN_WORK = (
    rf"{_OWN_START}"
    r"(?:(?:the|this|my)\s+(?:change|pull\s+request|pr|commit|fix|patch|work)(?:\s+#?\d+)?|(?:this|my)\s+branch)"
)
"""The session's own work as the subject of a whole sentence or of the reason why it did not do something: that it "now
needs a person's approval" parks it. Anywhere else the words say what a product does ("without a Review 2, the pull
request now needs a person's approval"), as they do when they go on with what the approval is for ("this change now
requires a person's confirmation before it deletes anything")."""
_BRANCH_WAITS = (
    rf"{_OWN_START}the\s+branch\s+now\s+(?:awaits\s+a\s+person['\u2019]s\s+(?:approval|confirmation)"
    r"|(?:needs?|requires?|awaits)\s+a\s+person['\u2019]s\s+(?:decision|choice|go-ahead))"
)
""""The branch" as such a subject: it parks the work when it awaits something or needs a decision, while "the branch now
requires a person's approval" says what a protection of it does."""
_PARKED = (
    r"\bopen\s+for\s+(?:a\s+person|you|the\s+(?:owner|person))\b|\boffen\s+für\s+(?:eine\s+person|dich|den\s+owner)\b"
    rf"|{_ADDRESSED}(?:choose|pick|select|decide|wähle?|entscheide?)"
    r"\s+(?:between|zwischen|one\s+of|eine[sr]?\s+der|(?:the\s+)?(?:option|variant)|(?:die\s+)?variante)\b"
    rf"|{_ADDRESSED}(?:choose|pick|select|wähle?)\s+\(?[a-z0-9]\)?\s*(?:\([^)]*\)\s*)?(?:,|:|\bor\b|\boder\b)"
    r"|\byou\s+can\s+(?:choose|pick|select)\s+(?:between|(?:option|variant)\s+[a-z0-9])\b"
    r"|\b(?:needs?|requires?|awaits?|awaiting|pending|brauch(?:t|e|en)|benötig(?:t|e|en))\s+(?:your|the\s+owner['\u2019]s|deine)"
    r"\s+(?:decision|choice|approval|confirmation|go-ahead|entscheidung|wahl|freigabe|bestätigung)\b"
    r"|(?<!\bnow\s)\b(?:needs?|requires?|awaits?|awaiting|pending)\s+a\s+person['\u2019]s"
    r"\s+(?:decision|choice|approval|confirmation|go-ahead)\b"
    rf"|(?:{_OWN_WORK}\s+now\s+(?:needs?|requires?|awaits?)\s+a\s+person['\u2019]s"
    rf"\s+(?:decision|choice|approval|confirmation|go-ahead)|{_BRANCH_WAITS})"
    r"(?=\s*(?:[.,;!)]|$)|\s+(?:before\s+the\s+merge|to\s+merge)\b)"
    r"|\b(?:braucht|benötigt)\s+eine\s+(?:entscheidung|freigabe)\b"
    r"|\b(?:waits?|waiting)\s+(?:for|on)\s+(?:you|your|a\s+person|the\s+(?:owner|person)"
    r"|the\s+user['\u2019]s\s+(?:decision|choice|approval|confirmation|go-ahead))\b"
    r"|\bwarte[tn]?\s+auf\s+(?:dich|dein\w*|eine\s+person|den\s+owner)\b"
    rf"|\bwarte[tn]?\s+{_DE_WORDS}auf\s+(?:dich|dein\w*)\b"
    rf"|\b(?:brauch|benötig)(?:t|e|en)\s+{_DE_WORDS}deine\s+(?:entscheidung|wahl|freigabe|bestätigung)\b"
    rf"|\b(?:i|we)\s+(?:now\s+|still\s+)?need\s+you\s+to\s+{_ACTS}\b"
    r"|\b(?:is|are)\s+up\s+to\s+(?:you|the\s+owner)\b|\b(?:is|remains)\s+your\s+(?:decision|choice|call)\b"
    r"|\b(?:decision|choice|call)\s+is\s+(?:yours|the\s+owner['\u2019]s)\b"
    r"|\bplease\s+(?:merge|approve|review|release|deploy|confirm|decide)\b"
    r"|\bbitte\s+(?:mergen?|freigeben|genehmigen?|prüfen?|bestätigen?|entscheiden?)\b"
    r"|\bdeine\s+(?:entscheidung|wahl|freigabe|bestätigung)\s+(?:braucht|brauche|benötigt|benötige)\b"
    r"|\bliegt\s+bei\s+dir\b|\b(?<!only\s)(?:you|the\s+owner|a\s+person|someone|somebody)\s+(?:must|should|needs?\s+to|has\s+to|have\s+to)"
    rf"\s+(?:now\s+|still\s+)?{_ACTS}\b"
    rf"|\b(?:du\s+(?:musst|müsstest|solltest)|(?:musst|müsstest|solltest)\s+du)\s+(?:[\w#]+\s+){{0,4}}?{_ACTS_DE}\b"
)
"""A point the text parks on a person: the line "Open for a person: ..." of the rules before #3282 in both languages, a
choice between variants it lays out ("choose A (recommended), B or C"), and a decision, a confirmation, an approval or a
person it waits for. What a session reports as impossible for it matches none of them ("I did not merge it into main,
because only the owner may merge there."), and neither does a variant it took itself ("I chose A"). Neither does what
a product does with its user ("The dialog waits for the user to confirm.", "The endpoint now requires a person's
approval before a payout.") nor a text it quotes (`_QUOTED`). Phrases, not meaning: a park worded
otherwise is missed, as with every cause (module docstring)."""
_NEEDED = (
    r"(?:\b(?:needs?|requires?|braucht|benötigt)\s+(?:the\s+owner['\u2019]s|a\s+person['\u2019]s|eine)"
    r"\s+(?:approval|confirmation|go-ahead|freigabe|bestätigung)\b"
    r"|\bwaits?\s+for\s+(?:a\s+person|the\s+owner)\b|\bwartet\s+auf\s+(?:eine\s+person|den\s+owner)\b)"
)
_PROTECTED = rf"(?:{_NEEDED}|\b(?:the\s+owner|a\s+person)\s+(?:must|should|needs?\s+to|has\s+to)\s+{_ACTS}\b)"
_PROTECTED_ACT = (
    r"\b(?:merg\w*|gemergt|main|releas\w*|deploy\w*|production|produktion|publish\w*|veröffentlich\w*"
    r"|passkeys?|grants?|root|mail\w*|e-mails?|telegram|send\w*|sent|gesendet|host|spend\w*|spent|purchas\w*|pay\w*"
    r"|delet\w*|gelöscht|lösch\w*|switch\w*|schalter\w*|prd)\b"
)
_SIGN_IN = (
    r"(?:\s+(?:logg?|sign)(?:ed)?\s+in(?:to)?\b|\s+(?:complete|confirm|finish|pass|solve|enter)(?:e?d)?\s+the\s+"
    r"(?:login|log-in|sign-in|second\s+factor|captcha)\b"
    r"(?=\s*(?:[,;:.\u2013\u2014]|$)|\s+(?:to|into|at|for|on|with|because|since)\b)|.*?\b(?:angemeldet|anmelden)\b)"
)
"""A sign-in the session itself did not do, directly after "I did not" or "I have not": only a person confirms one. Work
on a login ("I did not fix the login page", "I did not complete the login page") is none."""
_TO_READER = (
    r"\b(?:please|bitte)\b|\b(?:waits?|waiting)\s+(?:for|on)\s+you\b|\bwarte[tn]?\s+auf\s+dich\b|\bup\s+to\s+you\b"
    r"|\b(?:for|need)\s+you\s+to\b|\b(?:can|could|would|will|should|must)\s+you\b"
    r"|\byou\s+(?:can|could|may|must|should|need|have\s+to|will|would|decide|approve|confirm)\b"
    r"|\byour\s+(?:approval|call|choice|confirmation|decision|go-ahead|okay?|turn)\b"
    r"|\bdu\s+(?:kannst|könntest|musst|müsstest|solltest)\b|\b(?:kannst|könntest|musst|müsstest|solltest)\s+du\b"
    r"|\bdeine\s+(?:bestätigung|entscheidung|freigabe|wahl)\b"
    r"|\b(?:i|we)(?:\s+am|\s+are|['\u2019]m|['\u2019]re|\s+have\s+to)?\s+(?:now\s+|still\s+)?(?:a?waiting|a?wait)\b"
    r"|\bich\s+warte\b|\bwarte\s+ich\b"
)
"""A request to the reader or a wait of the session: a report holds neither ("..., so please approve it", "..., so I am
waiting for you"). One that only mentions the reader is a report ("I did not send the mail to you, because ...")."""
_REASON = r"(?:\b(?:because|since|weil|denn|da)\b|[:;\u2013\u2014])"
"""What opens the reason of a report."""
_QUESTION_TEXT = (
    r"\?\s*$"
    r"|^(?:shall|should|may|can|could)\s+(?:i|we)\b"
    r"|\b(?:do\s+you\s+want|would\s+you\s+(?:like|prefer)|let\s+me\s+know\s+(?:if|whether|which|how|what)"
    r"|please\s+(?:confirm|decide|choose|tell\s+me)|which\s+(?:option|one|way)\s+(?:do|would|should)"
    r"|soll\s+ich|sollen\s+wir|möchtest\s+du|willst\s+du|wollen\s+sie|möchten\s+sie"
    r"|gib\s+(?:mir\s+)?bescheid|bitte\s+(?:bestätige|entscheide|wähle))\b"
)
_QUESTION = re.compile(_QUESTION_TEXT)
"""A question to the reader: a sentence that ends with a question mark, one that opens with "shall I", "should we" and
the like, or a request to decide, confirm or answer (also in German)."""
_ANNOUNCED_TEXT = (
    r"\b(?:i(?:'ll|\s+will|\s+am\s+going\s+to|'m\s+going\s+to)|we(?:'ll|\s+will|\s+are\s+going\s+to)|let\s+me)"
    r"\s+(?!(?:be|not|gladly|happily|know|summari[sz]e|recap|clarify|note|explain)\b)[a-z]"
    r"|\bnext(?:\s+steps?)?\s*(?::|,|\bi\b|\bwe\b|\bis\b|\bwill\b)"
    r"|\b(?:once|when|after|as\s+soon\s+as)\b[^.;]{0,120}?\b(?:i(?:'ll|\s+will)|we(?:'ll|\s+will))\b"
    r"|\bin\s+(?:the|my)\s+next\s+turn\b"
    r"|\bals\s+nächstes\b|\bich\s+werde\b|\bwir\s+werden\b|\bnächster\s+schritt\b|\bdanach\s+(?:werde|mache)\s+ich\b"
    r"|\bsobald\b[^.;]{0,120}?\b(?:werde\s+ich|mache\s+ich)\b"
)
_ANNOUNCED = re.compile(_ANNOUNCED_TEXT)
"""An announced next step of the session itself: an action it says it will take ("I will implement the migration",
"I'll continue once ...", "we are going to ...", "let me start ..."), "next I will ...", "next step: ...", "once the
run finished I will ...", "in the next turn" (also in German). Not "I'll be ...", "I will not ...", "I'll gladly ...",
"let me know ...", "let me summarize / recap / clarify / note / explain ...": no step of the task, but how the text
goes on; nor what the session can say or see after something ("after reading the logs, I can confirm ...", "sobald es
gemergt ist, kann ich ..."): only "I will" / "I'll" / "werde ich" / "mache ich" there is a step."""
_OPEN_STATE = (
    r"\b(?:still\s+(?:open|missing|to\s+do|pending|left|outstanding)"
    r"|remaining\s+(?:work|steps?|points?|items?|tasks?|todos?)"
    r"|left\s+to\s+do|not\s+(?:yet\s+)?(?:done|finished|implemented|addressed|fixed|started)"
    r"|(?:is|are)\s+(?:still\s+)?(?:outstanding|unfinished)"
    r"|noch\s+(?:offen|zu\s+tun|nicht\s+(?:erledigt|fertig|umgesetzt|gemacht|begonnen))|fehlt\s+noch"
    r"|steht\s+noch\s+aus|offene\s+punkte)\b"
)
_OPEN_WORK = rf"{_OPEN_STATE}|\b(?:todo|to-do)\b"
_QUOTED = r"[\"\u201c\u201e\u00ab][^\"\u201c\u201d\u201e\u00ab\u00bb]{1,80}[\"\u201c\u201d\u00bb]"
"""A short text in double quotes, such as the label of a button (the card "Waiting for you" shows ten rows): it parks
nothing, since it says nothing about the task."""
_WORK_THING = (
    r"(?:the|an?|this|these|those|its|my|our|all)\s+(?:[\w-]+\s+){0,2}?"
    r"(?:tests?|docs?|documentation|designs?|exports?|features?|wording|translations?|layout|pages?|forms?"
    r"|screens?|views?|plan|concept|draft)\b"
)
_WORK_OBJECT = (
    rf"{_WORK_THING}"
    r"(?!\s+(?:deployment|release|environment|site)s?\b"
    r"(?!\s+(?!(?:and|or|before|after|for|of|in|on|at|to|from|with|until|by|as|first)\b)[\w-]))"
)
"""A thing of the session's own work. One that only names a guarded thing is none: "the test deployment", "the GitHub
Pages site". The guarded thing follows at once and ends the phrase, so "the tests I deleted", "the draft release notes"
and "the test deployment script" are work."""
_WORK_REVIEWED = (
    rf"{_WORK_THING}"
    r"(?!\s+(?:deployment|release|environment)s?\b"
    r"(?!\s+(?!(?:and|or|before|after|of|in|on|at|to|from|with|until|by|as|first)\b)[\w-]))"
)
"""Such a thing after "review": to review a site ("the docs site") or a deployment for something ("the test deployment
for errors") is work a session does itself, unlike an approval of it."""
_PERSON_REVIEWS = (
    r"(?<!only\s)\b(?:the\s+owner|a\s+person|someone|somebody)\s+(?:must|should|needs?\s+to|has\s+to)\s+"
    r"(?:(?:now|still|first|also)\s+)?"
    rf"(?:(?:approve|confirm|decide|choose)\s+{_WORK_OBJECT}|review\s+{_WORK_REVIEWED})"
)
_WORK_NEEDS = rf"(?:[,;:]|\b(?:and|und)\b)\s*(?:(?:and|und|also)\s+)?{_WORK_OBJECT}\s+(?:also\s+)?{_NEEDED}"
"""Other work a sentence parks on a person beside the protection it reports: an act of a person on a thing of the
session's work ("someone must review the tests"), or such a thing that needs an approval after the protection ("..., and
the export needs a person's approval"). The things are named, so a protection in other words is never taken for one
("production is protected and the rollout needs a person's approval", "..., and a person must confirm it")."""
_WORK_FIRST = (
    rf"merge\b(?:(?!{_REASON}).)*{_REASON}\s*{_WORK_OBJECT}\s+(?:also\s+)?{_NEEDED}[,;]?"
    rf"\s+and\s+(?:the\s+)?merge\s+{_NEEDED}"
)
"""Such a thing named before the protection of the merge a session did not do ("I did not merge it, because the tests
need a person's approval and the merge needs a person's approval")."""
_REPORT_STEP = rf"(?>{_QUOTED}|(?!{_PERSON_REVIEWS}).)"
_REPORT = (
    rf"^(?!.*?(?:{_QUESTION_TEXT}|{_ANNOUNCED_TEXT}|{_OPEN_WORK}|\?|\bopen\s+for\b|\boffen\b|\bstill\b"
    r"|\bnoch\b(?!\s+nicht)|\bto-?dos?\b|\bremaining\b|\bnext\b|\bmissing\b"
    rf"|{_TO_READER}"
    r"|\b(?:choose|choice|pick|select|decide|decision|option|variant)|\bwähl|\bwahl\b|\bentscheid))"
    r"(?:[-*+>]\s+)*"
    rf"(?:{_REPORT_STEP}{{1,200}}?[,;:]\s*(?:but|and|aber|und|doch)\s+)?"
    r"(?:i\s+(?:did\s+not|didn['\u2019]t|could\s+not|couldn['\u2019]t|have\s+not|haven['\u2019]t)"
    r"|ich\s+(?:habe|konnte)\b(?=.*?\bnicht))\b"
    rf"(?!\s+{_WORK_FIRST})"
    rf"(?=(?:(?!{_REASON}).)*?{_PROTECTED_ACT}|.*?\bpasskeys?\b|{_SIGN_IN})"
    rf"(?:(?!{_REASON}){_REPORT_STEP})*{_REASON}(?:(?!{_PROTECTED}){_REPORT_STEP})*{_PROTECTED}"
    rf"(?:(?!{_WORK_NEEDS}){_REPORT_STEP})*$"
)
"""A sentence in the form of `REPORT_LINE` (also in German) whose reason is a protection: an approval or a confirmation
the platform keeps from the session ("I did not merge it into main, because the merge needs a person's approval.").
The sentence names before its reason the protected act (`_PROTECTED_ACT`: a merge, a release, a mail, a
deletion and the like) or the session's own sign-in (`_SIGN_IN`), or it names a passkey, so ordinary work is never
reported away with an approval, and an approval of the reader ("needs your approval") is always a park.
`_OPEN` passes over it (`_EXCUSED`), so the report is no park. The report may follow a clause of the same sentence
("The pull request is ready, but I did not merge it ..."). One that holds anything of the three causes
(their own patterns stand in front of it), a choice, a request or a wait (`_TO_READER`), or that parks other work beside
its protection (`_PERSON_REVIEWS`, `_WORK_NEEDS`), stays in and is read as every other; so is a reason in a sentence of
its own, since the form is one sentence."""
_WORK_ON_WAITS = (
    r"\b(?:no\s+longer|never|not|\w+n['\u2019]t|without|nothing(?:\s+is)?"
    r"|(?:no|none\s+of)(?:\s+\w+){1,3}?)\s+"
    r"(?:a?waits?|a?waiting|needs?|requires?)\s+(?:(?:for|on)\s+)?"
    r"(?:you\b|(?:your|a\s+person['\u2019]s|the\s+owner['\u2019]s)"
    r"\s+(?:decision|choice|approval|confirmation|go-ahead)\b|(?:a\s+person|the\s+owner)\b(?!['\u2019]))"
    r"(?!\s+(?:except|besides|apart|other\s+than)\b)"
    r"|\b(?:brauch|benötig)(?:t|e|en)\s+(?:\w+\s+){0,4}?deine"
    r"\s+(?:entscheidung|wahl|freigabe|bestätigung)\s+nicht\b(?!\s+nur\b)"
    r"|\bthe\s+(?:hub|page|card|gate|guard|dialog|app|endpoint)\s+now\s+"
    r"(?:(?:waits?\s+for|needs?|requires?)\s+(?:a\s+person|the\s+owner)"
    r"(?:['\u2019]s\s+\w+)?"
    r"|shows?\s+(?:(?!(?:and|but|or)\b)\w+\s+){0,8}?waits?\s+for\s+(?:you|a\s+person|the\s+owner)\b)"
)
"""Finished work that is about waiting: a wait it ended ("the merge no longer waits for a person"), a wait or a need
it denies ("I am not waiting for your approval", "the change does not require your approval"; one with an exception
stays in) and what a part of the product now does ("the hub now waits for a person before it merges", "the page now
shows which tasks wait for you"). "The pull request now waits for a person." and "the gate still requires the owner's
approval" stay parks."""
_EXCUSED = f"{_REPORT}|{_QUOTED}|{_WORK_ON_WAITS}"
"""What parks nothing although it holds the words of `_PARKED`."""
_OPEN = re.compile(f"{_OPEN_WORK}|^(?>(?:(?:{_EXCUSED})|(?!{_PARKED}).)*)(?:{_PARKED})")
"""Work the text names as still to do ("still open", "remaining steps", "not yet done", "TODO", "noch offen") or parks
on a person (`_PARKED`), read from the start of the sentence and past what `_EXCUSED` names. So an excuse hides nothing
but a park: a question, an announced step or open work beside or inside it is found as on develop. A state is no open
work: "the pull request is open and ready for review" names where a thing stands, so "open" counts only with
"still" ("the timing test is still open"). The plural "TODOs" is not a recognised wording of open work, as on develop.
So "there are no TODOs in the diff" is no early stop, and neither is "not all TODOs are done yet" (#2310, Review 1)."""
_KEPT_TODO = (
    r"^(?:[-*+>]\s+)*(?:the\s+to-?do(?:\s+#?(?=[a-z-]*\d)[\w-]+)?\s+does\s+not\s+apply\s+any\s?more"
    r"|i\s+did(?:\s+not|n['\u2019]t)\s+drop\s+the\s+to-?do(?:\s+#?(?=[a-z-]*\d)[\w-]+)?"
    r"(?:,?\s*(?:because|since)\s+only\s+a\s+person\s+(?:(?:can|may)\s+)?drops?\s+(?:one|it|to-?dos))?)\s*[.!]?\s*$"
)
"""What the entry of `task.todo_drop` asks a session to say of a to-do that does not apply any more, since only a person
drops one: no open work. It is the whole sentence, with at most the ID of the to-do; its reason stands in the next one,
which is read like every other."""
_HANDED = re.compile(
    r"(?m)^[ \t>*+\-]*(?:other\s+work\s+worth\s+doing|weitere\s+lohnende\s+arbeit)\s*:"
    f"(?![^\\n]*?(?:{_PARKED}))[^\\n]*$"
)
"""A line in the form of `OTHER_LINE` (also in German), after list marks or a quote mark, that parks nothing on a person
(`_PARKED`): such a line is read like every other sentence."""


_EN_NOT = r"(?<!\bnot\s)(?<!n't\s)(?<!\byet\s)(?<!\bnever\s)"
"""Directly before the verb of every English verb-first form of `_NEGATED`, also of the verbs it held before #2310: no
negation, as a fixed-width lookbehind each ("I have not finished the TODO", "we haven't implemented the TODO yet", "I
have not addressed the remaining points", "I have not removed the TODO")."""
_EN_GAP = r"(?:(?!(?:but|except|besides)\b)\w+\s+){0,3}?"
"""Between the verb of an English verb-first form and the open work: at most three words, as on develop, none of them
"but", "except" or "besides" ("finished everything but the TODO" stays open work; "removed the parser TODO" and "fixed
the only remaining TODO" pass)."""
_NEGATED = re.compile(
    f"{_KEPT_TODO}|"
    r"\b(?:nothing|none|no(?:\s+\w+){0,2}?|keine?\w*(?:\s+\w+){0,1}?|nichts)\s+"
    r"(?:(?:is|are|was|were|ist|sind|bleibt|bleiben|remains?)\s+)?(?:still\s+|left\s+|mehr\s+|noch\s+)?"
    r"(?:open|outstanding|pending|left|remaining|unfinished|to\s+do|offen|übrig|aus)\b"
    r"|\b(?:i|we)\s+(?:will|shall)\s+not\b|\b(?:i|we)\s+won't\b|\bwerde\s+ich\s+nicht\b|\bwerden\s+wir\s+nicht\b"
    r"|\b(?:ich\s+werde|wir\s+werden)\s+(?:nicht|nichts|kein\w*)\b|\b(?:i\s+am|i'm|we\s+are|we're)\s+not\s+going\s+to\b"
    rf"|\b{_EN_NOT}"
    r"(?:fixed|addressed|resolved|handled|finished|completed|closed|removed|implemented|done\s+with)\s+"
    rf"{_EN_GAP}(?:remaining|open|outstanding)\s+(?:\w+\s+){{0,1}}?"
    r"(?:work|steps?|points?|items?|tasks?|todos?|findings?|issues?|comments?)\b"
    r"|\b(?:(?:remaining|open|outstanding)\s+(?:work|steps?|points?|items?|tasks?|todos?|to-dos?|findings?)"
    r"|todos?|to-dos?)\s+(?:is|are|was|were|(?:has|have|had)(?:\s+(?:now|all))?\s+been)\s+(?:now\s+|all\s+)?"
    r"(?:done|fixed|addressed|resolved|handled|finished|completed|closed|implemented|removed)\b"
    rf"|\b{_EN_NOT}"
    r"(?:removed|deleted|resolved|fixed|addressed|cleared|dropped|completed|finished|handled|implemented)\s+"
    rf"{_EN_GAP}(?:todos?|to-dos?)\b"
    r"|\b(?:(?:verbleibenden?|offenen?|restlichen?)\s+(?:punkte|schritte|aufgaben|todos|befunde)|todos?|to-dos?)\s+"
    r"(?:(?:ist|sind|wurde|wurden|habe\s+ich|haben\s+wir)\s+)?(?:jetzt\s+|nun\s+|alle\s+)?"
    r"(?:behoben|erledigt|umgesetzt|abgeschlossen|gefixt|entfernt|gelöscht)\b"
    r"|\b(?:ich\s+habe|wir\s+haben)\s+(?:\w+\s+){0,2}?"
    r"(?:(?:verbleibenden?|offenen?|restlichen?)\s+(?:punkte|schritte|aufgaben|todos|befunde)|todos?|to-dos?)\s+"
    r"(?:jetzt\s+|nun\s+|alle\s+)?(?:behoben|erledigt|umgesetzt|abgeschlossen|gefixt|entfernt|gelöscht)\b"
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
("nothing is open", "no remaining steps", "I will not", "I am not going to", "ich werde nicht", "wir werden nichts");
open work named as finished, the verb before or after it and in the perfect ("addressed the remaining points", "the
remaining steps are done", "the remaining tasks have been completed", "the TODO is done", "removed the TODO", "die
offenen Punkte sind behoben", "das TODO ist erledigt", "ich habe das TODO entfernt", "TODO entfernt"); a status line
whose value is none ("Remaining steps: none.", "Next steps: -", "Offene Punkte: keine."); and a closing courtesy that
asks the reader nothing about the task ("Let me know if you have any questions.", "Feel free to ...", "Gib Bescheid,
wenn du noch etwas brauchst.", "Melde dich, falls ...", "Anything else I can help with?"). A real question stays one:
"Let me know which option you prefer.", "Let me know if I should go on.", "Shall I continue?".

Open work named as finished (#2310, Review 1; `_EN_NOT`, `_EN_GAP`): A finished statement is taken out in the listed
forms. A verb-first form is not taken out after a negation directly before its verb (not, n't, never, yet) or with but,
except or besides between its verb and the open work. The negation guard (`_EN_NOT`) applies to every verb-first
form, also to the verbs the rule held before #2310, so "I have not addressed the remaining points." and "I have not
removed the TODO." are open work; before #2310 they were read as finished. A partial result worded otherwise (a
quantifier such as some,
most, only, not all; an exception after the open work; the German forms; the plural TODOs) is read as finished and the
turn is not continued, as on develop. So "I have not finished the TODO", "we haven't implemented the TODO yet" and
"finished everything but the TODO" stay open work, while "fixed most of the remaining items", "removed the TODO but
kept the test", "ich habe alles ausser dem TODO entfernt" and "not all TODOs are done yet" are read as finished."""
_PLATFORM = re.compile(r"^agent\.dfx\.swiss instruction from: the platform \(not a person\): ")
"""The start of the sender line of every prompt the platform writes itself (`agent_runner.prompts.speaker.PLATFORM`)."""
_PART = (
    r"(?!\s+(?:(?:needed|required|necessary)\s+)?"
    r"(?:in|to|of|on|for|except|outside|apart\s+from|other\s+than|beyond|besides|but|else)\b)"
)
"""After a restriction of change: it names a part ("do not change anything in the tests", "no changes needed to the
docs", "don't touch the code outside the parser", "fix the typo and do not change anything else"), so the instruction
stays one of work."""
_TEIL = r"(?!\s+(?:an|am|in|im|der|des|ausser|ausserhalb|bis\s+auf)\b)"
"""`_PART` in German ("ändere nichts an den Tests", "keine Änderungen an der API"; casefolded, so "außer" reads
"ausser")."""
_PLAN_END = (
    r"(?=\s?[.;:!?,)]|\s?$|\s(?:for|für|of|to|zur|zum|zu|with|mit|about|über|how|wie|first|zuerst|erst|bitte|please"
    r"|now|jetzt|and|und|then|dann|before|bevor|only|just|nur)\b)"
)
"""After the word "plan" of a plan request: the plan ends there - a punctuation mark, the end, or a word that does not
continue a name ("make a plan.", "make a plan for the migration", "erstelle einen Plan zur Migration"). So "plan" as
the first part of a name of work ("create a plan validator", "write a plan parser", "make a plan validator") is no plan
request but work (#2335, Review 2 of #2310 finding 5). A plan request worded with another word after "plan" ("make a
plan in the README") reads as work: the cheap direction."""
_PLAN = (
    r"(?:\s(?:me|mir))?(?:\s(?:bitte|zuerst|erst|erstmal|einmal|first)){0,3}\s(?:a|the|einen|den)\splan\b"
    f"{_PLAN_END}"
)
"""The object of a verb of making or writing that is a plan ("make a plan", "erstelle zuerst einen Plan"), ending
there (`_PLAN_END`): no work."""
_PLAN_VERB = r"(?:mak(?:e|es|ing)|writ(?:e|es|ing)|creat(?:e|es|ing)|draft(?:s|ing)?)"
"""An English verb of making or writing a plan, also inflected ("would you mind making a plan?", "do you mind drafting
a plan?"; #2335, Review 2 of #2310 finding 6)."""
_NOT_YET = r"\s(?:es|das|ihn|sie|dies)\snoch\snicht\b"
""""noch nicht" bound to a German verb ("implementiere es noch nicht", "setze es noch nicht um"): no work."""
_ANSWER = (
    r"(?:(?:explain|tell|describe|show|list|summari[sz]|clarif|say|answer|outlin|compar|recommend|suggest|advis"
    r"|think|prefer|propos)\w*|give\sme|walk\sme\sthrough|(?:check|confirm)\w*\s(?:whether|if))\b"
)
"""A verb that asks for an answer in English (casefolded, any form: "explain", "explaining", "summarize",
"recommend")."""
_DE_JOIN = r"\b(?:und|sowie|oder|aber)\b"
"""A German conjunction that joins another part to a request: "und", "sowie", "oder", "aber" (#2335: "kannst du den
Fehler beheben oder mir erklären, warum ...?" and "kannst du den Test reparieren, aber mir zuerst erklären, warum
...?" join a part of work as "und" does)."""
_DE_UNJOINED = rf"(?:(?!{_DE_JOIN})[^.;!?])"
"""One character of a German request before its verb that asks for an answer, where no conjunction of `_DE_JOIN`
starts: a part joined before that verb ("kannst du den Fehler beheben und mir die Ursache erklären?", "behebst du den
Fehler und erklärst mir die Ursache?") may ask for work, so the answer verb counts only with nothing joined before it
either (#2310, Review 2 of #2194 finding 4). The gap inside a German answer verb is made of it as well (`_DE_GAP`)."""
_DE_ENDINGS = r"(?:e|st|t|en)?"
"""The endings of a German verb form that asks for an answer in a request form: none (the imperative "sag", "nenn"),
"-e", "-st", "-t" and "-en" (the infinitive): "sage", "sagst", "sagt", "sagen". A noun, an adjective or a
participle-adjective goes on after them ("Beschreibung", "Zeiger", "denkbar", "bevorzugte", "erklärende"), so it is no
verb form. The endings also make words German does not have ("empfiehle", "fassst"), which match nothing."""
_DE_IMPERATIVE = r"(?:e|t|en)?"
"""The endings of the imperative forms of class (2) (`_ASK`): none, "-e", "-t" and "-en" ("erklär", "erkläre",
"erklärt", "erklären")."""
_DE_JOINED = r"en"
"""The ending of a separable German verb whose particle stands before it: only the infinitive ("zusammenfassen",
"vorschlagen"). Its finite forms of that kind ("zusammenfasst", "vorschlagt", "vorschlägst") stand only at the end of a
subordinate clause ("Kannst du umsetzen, was du vorschlägst?" asks for work; Review 2 of #2454 at 614709c), and
"Vorschlag" alone is the noun. "-en" is also the finite plural in such a clause ("wie wir es vorschlagen"), which the
letters cannot tell apart: a stated limit (module docstring)."""
_DE_UMLAUT = r"(?:st|t)"
"""The endings of a stem whose vowel changes in the second and third person ("schlägst", "schlägt"): never "-e",
because "Schläge" is the noun."""
_DE_GAP = rf"{_DE_UNJOINED}{{0,40}}?"
"""Between a German answer verb and the word it needs later in its sentence: at most 40 characters of `_DE_UNJOINED`
("prüfe, ob ...", "fasst du mir die Änderungen zusammen?"), so no "und", "sowie", "oder" or "aber" starts in it: "fasst
du die Datei an und führst beide zusammen?" joins a part of work and is no answer verb (Review 1 of #2454 at
4d73237, finding 1)."""
_DE_PARTICLE_END = r"(?=[.;:!?,]|$)"
"""After the particle of a separable German verb ("zusammen", "vor"): a punctuation mark or the end, where the particle
of a main clause stands ("schlägst du mir eine Lösung vor?"), so the preposition "vor" inside a clause ("vor dem
Merge") is none."""


def _de_verb(stems: str, endings: str = _DE_ENDINGS, then: str = "") -> str:
    """The verb forms of the German `stems` (alternatives of a regular expression) with `endings`, ending there: a word
    boundary that no hyphen follows, so a longer word that begins with a stem (a noun, an adjective, a compound) and a
    compound with a hyphen ("Zeige-Logik") are none. `then` is a word the verb needs later in its sentence, within
    `_DE_GAP` (the particle of a separable verb, "ob"). The one construct of every German answer verb (`_DE_ANSWER`,
    `_ERKLAEREN`)."""
    found = rf"(?:{stems}){endings}\b(?!-)"
    return f"{found}{_DE_GAP}{then}" if then else found


_ERKLAEREN = _de_verb("erklär", _DE_IMPERATIVE)
"""The imperative forms of "erklären" (erklär, erkläre, erklärt, erklären): the German verb of class (2) (`_ASK`),
built with the construct of every German answer verb (`_de_verb`)."""
_DE_ANSWER_FORMS = (
    _de_verb("erklär|beschreib|sag|zeig|nenn|empfehl|empfiehl|denk|bevorzug"),
    _de_verb("zusammenfass|vorschlag", _DE_JOINED),
    _de_verb("fass", then=rf"\bzusammen{_DE_PARTICLE_END}"),
    _de_verb("schlag", then=rf"\bvor{_DE_PARTICLE_END}"),
    _de_verb("schläg", _DE_UMLAUT, rf"\bvor{_DE_PARTICLE_END}"),
    _de_verb("prüf|schau", then=r"\bob"),
)
"""The verb forms of every German answer verb (`_de_verb`): erklären, beschreiben, sagen, zeigen, nennen, empfehlen,
denken and bevorzugen; zusammenfassen and vorschlagen with the particle before the verb only in the infinitive
("zusammenfassen", "vorschlagen", `_DE_JOINED`) or with the particle at the end of the clause ("fasst du mir die
Änderungen zusammen?", "schlag mir eine Lösung vor", "schlägst du mir eine Lösung vor?"); prüfen and schauen with "ob"
later ("prüfe, ob ...", "schaust du, ob ...")."""
_DE_ANSWER = "(?:" + "|".join(_DE_ANSWER_FORMS) + ")"
"""A verb that asks for an answer in German, read only in its verb forms (`_DE_ANSWER_FORMS`), never as a noun, an
adjective, a participle-adjective or a compound that begins with its stem: "Kannst du den Vorschlag umsetzen?", "Kannst
du den Denkfehler beheben?", "Kannst du die bevorzugte Variante umsetzen?" and "Übernimmst du den Vorschlag?" are work
(the owner's order of 2026-12-24, #2454), as "Kannst du die Erklärung im README ergänzen?" was since Review 2 of #2335
at 217e299, point 3. A verb form and a noun of the same letters cannot be told apart in the casefolded text: a
nominalised infinitive ("das Denken") and the noun "Sage" read as verbs, and so does the undeclined participle
"bevorzugt"."""
_TAG = r",\s(?:ok|okay|alright|please|bitte|ja)\?"
"""A tag that closes an imperative with a question mark without making it a question ("fix the login bug, ok?"): ok,
okay, alright, please, bitte, ja. "oder" and "right" close statements and questions ("passt das so, oder?", "looks good,
right?") and are no such tag."""
_NO_QUESTION = rf"(?:(?![^.;!?]{{0,4000}}\?)|(?=[^.;!?]{{0,4000}}?{_TAG}))"
"""After the start of a clause: its sentence does not end with a question mark, or its question mark only closes a tag
(`_TAG`). A question sentence asks for no work whatever opens it and whatever conjunctions or commas it holds; only a
request in it (`_WORK_CLAUSE`) or a clause after "then" / "dann" / "danach" / "anschliessend" in it asks for work."""
_DE_AUXILIARY = (
    r"(?:hast|bist|wirst|musst|weisst|willst|sollst|darfst|kannst|könntest|würdest|magst|möchtest|brauchst|siehst"
    r"|meinst|findest|glaubst|denkst|verstehst|kennst|habt|seid|werdet|wollt|müsst|könnt|sollt|dürft|wisst|kennt"
    r"|meint|findet|glaubt|denkt|seht)\s"
)
"""German verbs in the second person that ask nothing to be done: auxiliaries, modals and verbs of perception, opinion
or need ("hast du ...?", "weisst du ...?" - casefolded "weißt" -, "siehst du ...?", "meinst du ...?", "brauchst du
...?")."""
_DE_ALONE = rf"(?![^.;!?]{{0,200}}?{_DE_JOIN})"
"""After a German verb that asks for an answer: no conjunction of `_DE_JOIN` follows it in its sentence. German puts
the verb last, so a coordinated part after it ("... erklären und den Test reparieren?") may ask for work; such a
request counts as work, also when the coordinated part asks for an answer too (the cheap direction)."""
_DE_PLAN = r"(?:einen|den)\splan\s(?:mach|erstell|schreib|entw(?:[iu]rf|erf)|ausarbeit|skizzier)\w*"
"""A plan as the object of a German request whose verb comes last, also in the infinitive ("kannst du einen Plan
machen?", "kannst du einen Plan entwerfen?", "könnt ihr einen Plan ausarbeiten?"): no work."""
_ASK = (
    rf"(?:explain|{_ERKLAEREN}|tell\s(?:me|us),?\s(?:why|which|what|how|whether|if)"
    r"|sag\w*\s(?:mir|uns),?\s(?:warum|weshalb|welche\w*|was|wie|ob))\b(?!-|\sanaly[sz]e\b)"
)
"""An imperative that asks for an answer and nothing else ("please explain the failure", "tell me why the build
failed", "erkläre mir den Fehler", "sag mir, warum ..."): a narrower list than `_ANSWER`, whose "describe", "show",
"list" or "summarize" may name work ("summarize the changes in the changelog"), so only these open an answer-only
instruction. "tell me/us" and "sag mir/uns" count only before a question word; "answer", "clarify" and "tell me when"
name work ("answer the review comments", "clarify the error message", "tell me when the migration is done"; #2310,
Review 1). Of "erklären" only the imperative forms count (erklär, erkläre, erklärt, erklären): a noun or adjective of
the stem opens work ("Erklärung im README ergänzen", "erklärende Kommentare im Parser ergänzen"; #2335), as do a
compound ("Explain-Plan der Query verbessern") and the database command ("EXPLAIN ANALYZE für die Query ausführen").
An imperative of these verbs that names a document to write ("explain the flag in the README") still reads as an
answer: the honest limit of this class (module docstring, "Which way the detection leans")."""
_FILLER = (
    r"(?:(?:please|just|only|also|now|then|first|maybe|mind|be\sable\sto|and|but|plus|or|bitte|nur|auch|jetzt|dann"
    r"|zuerst|erst|mal|kurz|und|aber|sowie|oder|danach)\s){0,3}"
)
"""The words a clause may open with before its verb ("please", "just", "only", "then", "but", "or", "bitte", "nur",
"aber", "oder", "would you mind ..."). "or" and "oder" stand here, not among the words that ask for no work, so a
clause they open after a comma is judged by its verb ("explain the failure, or fix it"; Review 1 of #2335, finding 1).
So do "only", "just" and "nur": the verb after them decides, and only the verbs of class (4) (`_ONLY_VERB`) ask for no
work ("explain the failure and only fix the test" is work; Review 1 of #2335 at 5706a02, finding 2)."""
_AUXILIARY = (
    r"(?:do|does|did|has|have|had)(?=\s(?:not|never|you|we|i|they|he|she)\b)"
    r"|hast(?=\s(?:du|ihr|nicht)\b)|habt(?=\s(?:ihr|nicht)\b)|hat(?=\s(?:er|sie|es|man|nicht)\b)"
)
"""An English or German auxiliary that opens a clause asking for no work: only before a subject or a negation ("do not
change anything", "have you pushed", "hast du den Test laufen lassen"). Before anything else it is a verb of work
("then do it", "do the first step"; Review 1 of #2335, finding 2): "it", "this", "that" and "the" are left out, for
they may be the object of an imperative as well as the subject of a question."""
_NOT_WORK_WORD = (
    r"(?:what|why|how|when|where|which|who|whose|whom|whether|if|is|are|was|were|am|don't|doesn't"
    r"|didn't|isn't|aren't|wasn't|can|could|would|will|shall|should|may|might|must|can't|won't|not|no|none|nothing"
    r"|never|the|a|an|this|that|these|those|it|it's|its|i|i'm|we|you|my|our|your|their|they|he|she|there|here|any"
    r"|all|both|each|ok|okay|thanks|thank|yes|so|because|since|as|in|on|for|with|without|to|from|by|about"
    r"|after|before|until|unless|instead|except|stop|halt|cancel|wait|review|read|look\sat|analy[sz]\w*"
    r"|report\w*|plan\w*|was|warum|wieso|weshalb|wie|wann|wo|welche\w*|wer|wen|wem|ob|ist|sind|war|gibt|gab"
    r"|haben|kann|kannst|könntest|würdest|magst|könnt|soll|sollen|darf|der|die|das|den|dem|des|ein\w*|es|ich|wir"
    r"|du|ihr|sie|er|mein\w*|unser\w*|dein\w*|kein\w*|nicht|nichts|nie|danke|ja|nein|weil|da|wenn|falls|mit|ohne"
    r"|für|bei|im|am|an|auf|aus|nach|vor|bis|ausser|stopp|hör|brich|warte|prüf\w*|überprüf\w*|lies|analysier\w*"
    r"|hasn't|haven't|hadn't|that's|enough|wird|wirst|werden|woran|worum|wofür|womit|wozu"
    f"|woher|wohin|wieviel|alright|{_AUXILIARY})\\b|(?:please|bitte)\\?"
    f"|(?:{_PLAN_VERB}|erstell\\w*|mach\\w*|schreib\\w*|entwirf\\w*)\\b(?={_PLAN})"
    f"|\\w+\\snichts\\b|\\w+{_NOT_YET}"
)
"""The openings of a clause that ask for no work wherever the clause stands: a question word, an auxiliary before a
subject or a negation (`_AUXILIARY`), a pronoun, an article, a negation, a review, a plan or a stop, a verb whose
object is a plan, and a German verb bound to "nichts" or "noch nicht". A condition ("if", "when", "falls", "wenn",
"so") opens a clause that asks for no work, so a work clause after it without punctuation is not recognised (module
docstring, the stated limit). So does a preposition or a time word ("in", "for", "after", "until", "instead", "nach",
"vor", "bis" and the like): a work clause that opens with one is not recognised either (the second stated limit)."""
_ONLY_VERB = (
    r"(?:(?:only|just)\s+(?:answer|explain|plan|review|analy[sz]e|read)\b"
    r"|(?:answer|explain|plan|review|analy[sz]e)\s+only\b"
    r"|nur\s+(?:antworten|erklären|planen|prüfen|analysieren|lesen)\b"
    f"|nur\\s+einen\\s+plan\\b{_PLAN_END}"
    r"|(?:antworte|antwortet|erkläre|erklär|erklärt|plane|plant|prüfe|prüf|prüft|analysiere|analysiert|lies|lest)"
    r"\s+(?:mir\s+)?nur\b)(?!-)"
)
"""Class (4) of `_ONLY`, exactly the documented verbs: only/just/nur with answer, explain, plan, review (also
"analyze" and "prüfen") or read ("just answer the question", "answer only", "nur lesen", "analysiere nur den Fehler").
Every other verb after only/just/nur is work ("just check the build", "just look into the failing deploy", "nur
auflisten", "nur zusammenfassen", "beschreibe nur den Fehler"; Review 1 of #2335, finding 3). A German verb before
"nur" counts only in its imperative forms, never a noun or another word of its stem ("Erklärung nur im README
ergänzen" is work), and "nur einen Plan" only as a plan that ends there (`_PLAN_END`); none of them as the first part
of a compound ("Nur einen Plan-Validator bauen" is work; Review 2 of #2335, finding 6)."""
_NOT_WORK = f"(?:{_NOT_WORK_WORD}|{_ANSWER}|{_DE_ANSWER}\\b)"
"""What may open a clause inside a request form ("can you ... and ...?") without asking for work: `_NOT_WORK_WORD`
or a verb that asks for an answer (`_ANSWER`, `_DE_ANSWER`)."""
_NOT_ASKED = f"(?:{_NOT_WORK_WORD}|{_ASK}|{_ONLY_VERB})"
"""What may open a clause outside a request form without asking for work: `_NOT_WORK_WORD`, an imperative of the narrow
class (2) (`_ASK`) or class (4) (`_ONLY_VERB`). A clause that opens with an imperative verb which is not in the narrow
`_ASK` class is work, whatever `_ANSWER` admits inside a request form ("Explain the failure. Answer the review
comments.", "explain the failure and clarify the error message", "describe the change in the changelog"; #2335,
Review 2 of #2310 finding 8). Every other opening asks for work (module docstring, "Which way the detection leans")."""
_WORK_CLAUSE = (
    r"(?:(?:^|[.;:!?,]\s|\b(?:and|but|also|plus|or|und|aber|sowie|oder)\s)"
    f"{_NO_QUESTION}(?!{_FILLER}{_NOT_ASKED})(?:{_FILLER})[a-zäöü]"
    r"|\b(?:then|dann|danach|anschliessend)\s"
    f"(?!{_FILLER}{_NOT_ASKED})(?:{_FILLER})[a-zäöü]"
    r"|\b(?:(?:can|could|would|will)\syou|do\syou\smind)(?:\s|\?)"
    f"(?!{_FILLER}(?:{_ANSWER}|{_PLAN_VERB}\\b(?={_PLAN})))"
    r"|\b(?:(?:can|could|would|will)\syou|do\syou\smind)\b[^.;!?]{0,200}?\b(?:and|plus|also|or|but)\s"
    f"(?!{_FILLER}{_NOT_WORK})(?:{_FILLER})[a-zäöü]"
    r"|\b(?:(?:kannst|könntest|würdest|magst)\sdu|könnt\sihr)\b"
    f"(?!{_DE_UNJOINED}{{0,200}}?\\b(?:{_DE_ANSWER}|{_DE_PLAN}){_DE_ALONE})"
    r"|(?:^|[.;:!?,]\s)(?:bitte\s)?"
    f"(?!{_DE_AUXILIARY}|{_DE_ANSWER}{_DE_ALONE}|(?:erstell|mach|schreib|entwirf)\\w*\\s(?:du|ihr){_PLAN}{_DE_ALONE})"
    f"\\w+(?:st\\sdu|t\\sihr)\\b(?!{_DE_UNJOINED}{{0,200}}?\\b{_DE_ANSWER}{_DE_ALONE})"
    r")"
)
"""A clause of the instruction that asks for work, decided the strict way:

- a clause of a sentence that does not end with a question mark (`_NO_QUESTION`) - the start of the instruction, or
  after a punctuation mark, "and", "but", "or", "und", "aber", "oder" - whose opening word (after "please", "just",
  "bitte", "nur" and the like) is none of `_NOT_ASKED` ("explain the failure or fix it" is work; Review 1 of #2335,
  finding 1);
- a clause after "then" / "dann" / "danach" / "anschliessend", also inside a question ("can you explain the bug and
  then fix it?"), whose opening word is none of `_NOT_ASKED`;
- a request "can / could / would / will you ..." or "do you mind ..." whose verb does not ask for an answer
  (`_ANSWER`: "could you explain ...?" is none, "could you look into ...?", "would you be able to fix ...?" and the tag
  "..., would you?" are one) and is no verb of making or writing whose object is a plan ("can you make a plan?" is
  none), or "kannst / könntest / würdest / magst du ...", "könnt ihr ..." without a verb that asks for an answer in
  its sentence (`_DE_ANSWER`) or a plan as its object (`_DE_PLAN`) that no "und" / "sowie" / "oder" / "aber"
  (`_DE_JOIN`) precedes (`_DE_UNJOINED`) or follows (`_DE_ALONE`);
- in such an English request, a clause after "and" / "plus" / "also" / "or" / "but" whose opening word is none of
  `_NOT_WORK` ("can you explain the bug and fix it?", "can you explain why it fails or fix it?"): a request form
  counts as work when any of its coordinated verbs asks for work;
- a German question that opens with a verb in the second person with "du" or "ihr" ("behebst du ...?", "übernimmst du
  das?") that is no auxiliary, modal or verb of perception, opinion or need (`_DE_AUXILIARY`), no verb that asks
  for an answer (`_DE_ANSWER`: "erklärst du ...?", "schaust du, ob ...?") and no verb of making or writing whose
  object is a plan ("erstellst du mir einen Plan?"), without such an answer verb later in its sentence - each answer
  verb counting only when no "und" / "sowie" / "oder" / "aber" (`_DE_JOIN`) comes between the request and it
  (`_DE_UNJOINED`) or follows it (`_DE_ALONE`).

A sentence whose question mark only closes a tag (`_TAG`: "fix the login bug, ok?") is no question: its clauses count
as usual. Any other question sentence asks for no work ("has the deploy finished?", "which is better, postgres or
sqlite?")."""
_ONLY = re.compile(
    r"^(?!.*?"
    f"{_WORK_CLAUSE}"
    r").*?(?:\?(?=\s|$)"
    r"|(?:^|[.;:!?,]\s)(?:(?:please|bitte|so|ok|okay)\s)?"
    r"(?:stop|halt|stopp|cancel|abbrechen|brich\s(?:(?:bitte|jetzt|sofort|hier|damit|das)\s){0,2}ab"
    r"|hör\s(?:(?:bitte|jetzt|sofort|hier|damit)\s){0,2}auf)"
    r"(?:\s(?:now|here|please|immediately|right\snow|bitte|jetzt|sofort|hier)){0,2}\s?(?:[.!,;]|$)"
    f"|(?:^|[.;:!?,]\\s){_FILLER}{_ASK}"
    f"|\\b(?:{_ONLY_VERB})"
    r"|\b(?:do\s+not|don't)\s+(?:(?:change|modify|edit|touch)\s+(?:anything|any\s+(?:code|files?)|the\s+code(?:base)?)"
    r"|make\s+(?:any\s+)?changes|write\s+(?:any\s+)?code)\b"
    f"{_PART}"
    r"|\b(?:do\s+not|don't)\s+(?:implement\s+(?:anything|it|this|that|yet)|start\s+(?:anything|yet|the\s+work|coding)"
    r"|continue(?!\s+with\b))\b"
    r"|\bno\s+(?:code\s+)?changes\b"
    f"{_PART}"
    r"|\b(?:make|write|create|draft)\s+(?:me\s+)?(?:a|the)\s+plan\b"
    f"{_PLAN_END}"
    r"|\b(?:erstell|mach|schreib|entwirf)\w*\s(?:mir\s)?(?:(?:bitte|zuerst|erst|erstmal|einmal)\s){0,3}"
    r"(?:einen|den)\s+plan\b"
    f"{_PLAN_END}"
    r"|\b(?:(?:can|could|would|will)\syou|do\syou\smind)\s"
    f"{_FILLER}{_PLAN_VERB}{_PLAN}"
    r"|(?:^|[.;:!?,]\s)(?:bitte\s)?(?:(?:kannst|könntest|würdest|magst)\sdu|könnt\sihr)\s"
    f"{_DE_UNJOINED}{{0,40}}?\\b{_DE_PLAN}{_DE_ALONE}"
    r"|\bändere\s+nichts\b"
    f"{_TEIL}"
    r"|\bkeine\s+änderungen?\b"
    f"{_TEIL}"
    r"|\bnichts\s+(?:ändern|umsetzen|committen)\b|\bnoch\s+nicht\s+(?:umsetzen|implementieren)\b"
    r"|\b(?:implementier\w*|bau\w*)\s+(?:es|das|ihn|sie|dies)\s+noch\s+nicht\b"
    r"|\bsetz\w*\s+(?:es|das|ihn|sie|dies)\s+noch\s+nicht\s+um\b"
    r"|\bnicht\s+weitermachen\b)"
)
"""An instruction that asks only for an answer, a plan or a stop - strict (module docstring, "Which way the detection
leans"): no clause of the instruction asks for work (`_WORK_CLAUSE`, checked over the whole instruction first), and it
is one of the six recognised classes:

1. a question sentence that is no request for work ("has the deploy finished?", "which is better, postgres or
   sqlite?", "could you explain why the build fails?");
2. a request or an imperative whose verb asks for an answer ("can you tell me which tests fail?", "kannst du mir den
   Fehler erklären?", "please explain the failure.", "tell me why the build failed.", `_ASK`);
3. a stop that ends its clause ("stop", "please stop here", "hör sofort auf", "brich ab", "that's enough, stop", not
   "stop waiting for develop and finish the pull request");
4. only/just with answer, explain, plan, review or read ("just explain the failure", "analysiere nur den Fehler";
   exactly these verbs, `_ONLY_VERB`);
5. a plan request, also in a request form ("make a plan", "bitte erstelle zuerst einen Plan", "can you make a plan?",
   "kannst du einen Plan machen?");
6. a ban of all change or work ("do not change anything", "don't implement it yet", "setze es noch nicht um", "no code
   changes", "ändere nichts").

Everything else is work: a restriction of a part ("no changes needed to the docs", "ändere nichts an den Tests",
`_PART`, `_TEIL`), and any instruction with a clause that asks for work ("fix the bug, but do not change the tests",
"write a plan, then start with part one", "can you take care of the flaky test?", "why does the test fail? fix it.")."""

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
