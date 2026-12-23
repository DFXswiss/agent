"""A moved target branch is never a reason to wait (ADR-497): the platform answers a session that ends its turn with
it as the reason.

On 2026-12-02, with more than thirty open pull requests, `develop` moved every few minutes and sessions stopped for
that reason: a finished change did not run its suite "until develop stops moving", others merged `develop` again at
every move and went idle with "develop moved again, merged, not tested". The session rules (`images/harness/RULES.md`,
"A moved target branch is never a reason to wait") forbid it; this check catches the case when it happens anyway.

**Which sessions** (`run_once`, in the tick of the daemon task `github_pr_watch`, `events.TICK_S`): the main sessions
of the tasks with a pull request they opened on this device (`CANDIDATES`, also pull requests from a fork).
A turn end is named by the ID of the session's last assistant message. Its check is stored in `runner.moved_target`
(runner migration `0059_moved_target`) and is final once its outcome is known - no excuse, legitimate, a conflict,
nothing to work on, answered or exhausted - so a turn end is counted and answered once, also over a restart of the
daemon. A check that is not final - GitHub cannot say yet, or the answer of a counted case could not be handed over -
is repeated in the next tick; a counted case only retries the hand-over and reads nothing from GitHub again. A
session whose last check is final, confirmed by a second check, and that started no turn since (`settled`,
`TURN_START`) costs one transaction of four reads per tick (the session, its row, its turn start and whether it is
settled): its drafts are not read again.

**Detection** - structured signals first, the session's text only as narrow as possible:

1. the session is `idle` or `suspended` and its last turn ended normally (its newest turn end in the session's drafts
   is `Stop`; a `StopFailure` is `model.retry`'s);
2. its final text (`subagents.results.final_text`) has a clause (a sentence, split at `;` and `:`) that gives the
   target branch's moving as the reason to wait, stop or leave work for later (`CAUSES`: "develop moved, so I wait",
   "since develop is a moving target I test at the end"), that names it next to tests or reviews left undone
   ("develop moved again, merged, not tested"), that waits for it to stand still (`STILL`) or that waits for a "final
   state" (`FINAL`); or the moving in one part and only holding the work in the part right after it (`HOLD`: the next
   clause, the next piece after a comma, a dash or an "and" before a new subject, or the first piece of the next
   sentence); English and German. A phrase whose negation is bound
   to the waiting, pausing, stopping or deferring (`NEGATED`: "never a reason to wait", "I did not wait for it",
   "I do not pause or defer anything", "kein Grund zu warten", "ich warte nicht") states the rule and is taken out;
3. the turn did not end for a legitimate reason (`LEGITIMATE`): a `human.question`, `human.approval` or
   `person.request` of the session since the last prompt of a person (a person is asked and has not answered), a
   `task.complete` or a passing `review.verdict` of the task that succeeded in the last turn (`TURN_START`: the
   session's last accepted prompt of a person or of the platform; finished work, also by a subagent), a `test.run` of
   the task still running, or a subagent at work; operations that were refused, denied, duplicates, failed or expired
   count for nothing;
4. GitHub reports no conflict for the session's open pull requests and at least one of them is still a draft
   (`conflicted`): `mergeable` false or `mergeable_state` `dirty` is a conflict being resolved, every open pull
   request out of draft is finished work, a closed or merged one (or one outside the workgroup's repositories, or one
   GitHub refuses for good: `lasting`) is nothing to work on - all final and left alone. When GitHub cannot say
   now - `mergeable` still unknown, no identity (also while the task owner, whose identities the check
   uses like the conflict watch, `acting.writing_owner`, ADR-636, no longer writes in the workgroup), a passing refusal,
   the account's quota below its reserve (`client.low()`, HOT-52) - the check is repeated in the next tick.

**What happens**: every case is counted once (`Counts.found`, metric `agent_runner_device_target_moved_idle_total`,
since the daemon started) and reported as outbox audit `runner.alert` `{alert: "target_moved_idle", value: <answers
in a row>}` with the task and the session, which the people of the workgroup see in its audit; the log line
`runner.github moved_target found` names the session. The session then gets the platform's answer `ANSWER` (sender
line `speaker.PLATFORM_RULE`, attributed to the person of its last turn, `credentials.acting.continue_turn`, cause
`branch`, one prompt ID per turn end, `answer_id`, so a repeated hand-over is the same prompt to the guest; a
suspended session is resumed for it, as for the conflict watch's notice), under the deliverer's lock, only while no
prompt of a person waits for it (that prompt starts the next turn anyway) and no credit or model pause holds it. A
guest that refused the prompt has not registered it: its row goes; `state_conflict` means handed over only when the
guest accepted this prompt (`platform_prompt.accepted_at`), else the session's guest session ended. At most
`MAX_ANSWERS` answers in a row per session (reset by a turn end that is not such a case): after that the case is still
counted and reported (`exhausted` in the log), so a session that does not follow the rule is shown to people instead
of being woken forever. Where the hub's turn rules of a mode on for the task say so (`answer_turn_end` false, the
coordinator mode; `UNANSWERED`, ADR-1417 addendum of 2026-12-21) the case is counted and reported as well, but not
answered (`unanswered` in the log): the hub's next job continues the session.
For a task whose hand-back no job of the hub continues the hub sends no turn rules (ADR-1417 addendum "The hand-back"),
so its case is answered as for every task.

**Limits** (ADR-497): the text check reads only clauses that tie the target branch's moving to waiting or deferring,
or wait for a standing target or a final state; a session that stops for that reason without saying so, or says it in
other words, is not caught. Subagent sessions
are not checked (their parent reads their result and is checked when it ends its turn), nor pull requests opened by a
person or on another device.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import re
from collections.abc import Awaitable, Callable, Iterable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import app, ops, pulls, quota, stand_in
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.operations import records as op_records
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import results

ALERT = "target_moved_idle"
ACTIVE = frozenset({"idle", "suspended"})
"""The states of a session whose turn end is checked and answered: never during a turn."""


@dataclass(frozen=True)
class Candidate:
    """A pull request a task opened on this device, with the task's newest live main session (`CANDIDATES`)."""

    session_id: str
    repo: str
    number: int


MAX_ANSWERS = 2
COUNTS_ATTRIBUTE = "github_moved_target_counts"
LINE = speaker.check(speaker.PLATFORM_RULE)
CAUSE = "branch"
"""The cause of its `runner.platform_prompt` row: an answer about the pull request's branch, as the conflict watch's
notice."""
ASKED = ("human.question", "human.approval", "person.request")
"""A person was asked: open until the next prompt of a person."""
REFUSED = ("rejected", "denied", "duplicate", "failed", "expired")
"""Operation states that did nothing: they ask nobody and finish nothing (a `duplicate` repeats a request whose own
row counts by itself)."""
WORKING = (*records.START_CHAIN, "working", "resuming")
"""States of a subagent the session waits for."""
FINAL_REFUSALS = frozenset({"not_found", "gone", "forbidden"})
"""GitHub refusals of one pull request that last (it, or the access to it, is gone): that pull request is nothing to
work on. A `forbidden` for single sign-on (`sso`) and an `unauthorized` token are fixed by a person: passing."""


def lasting(exc: GitHubError) -> bool:
    """Whether a refusal of one pull request lasts (`FINAL_REFUSALS`, never a single sign-on)."""
    return exc.kind in FINAL_REFUSALS and not exc.sso


CONFLICT, CLEAN, READY, NONE, UNKNOWN = "conflict", "clean", "ready", "none", "unknown"
QUOTE_MAX = 300
ANSWER = (
    "Your last turn ended with the target branch of your pull request as the reason to wait, pause or leave work for"
    ' later: "{quote}". That is never a reason. The rule: a moved target branch is never a reason to wait, to pause, to'
    ' defer tests or reviews or to leave work unfinished; "final state" always means the state of your own change.'
    " GitHub reports no conflict for {pulls}, so the target branch holds up nothing. Continue now with the next open"
    " step of your task on"
    " the current head (tests, reviews, reports, whatever your task and the repository's rules still require), and"
    " finish it."
)

# -- detection --------------------------------------------------------------------------------------------------------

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
although it names none."""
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


def _excuse(clause: str) -> bool:
    return bool(STILL.search(clause) or FINAL.search(clause) or any(cause.search(clause) for cause in CAUSES))


def _held(first: str, then: str, reported: bool) -> bool:
    """Whether `first` names the moving and `then`, right after it, only holds the work (`HOLD`); a bare stop after
    finished tests or reviews reported earlier (`reported`, `DONE`, `_STOP_ONLY`) ends finished work."""
    if (reported and _STOP_ONLY.search(then)) or OUTSIDER.search(then):
        return False
    return bool(MOVED.search(first) and HOLD.search(then))


def reason(text: str) -> str | None:
    """The first sentence of `text` that names a moved target branch as the reason to wait, stop or defer (module
    docstring, item 2): in one clause, or the moving in one part and the holding in the next one (`HOLD`: the next
    piece of the clause, the next clause, or the first piece of the next sentence - then both sentences); as written;
    None when there is none."""
    reported = False
    last, before = "", ""
    for raw in _SENTENCES.split(text):
        sentence = " ".join(raw.split())
        clauses = [NEGATED.sub(" ", clause) for clause in _CLAUSES.split(sentence.casefold())]
        # a report of finished tests or reviews before or anywhere in the sentence ends a bare stop as finished work
        reported = reported or any(DONE.search(clause) for clause in clauses)
        if _held(last, _PARTS.split(clauses[0])[0], reported):
            return f"{before} {sentence}"
        for index, clause in enumerate(clauses):
            following = clauses[index + 1] if index + 1 < len(clauses) else ""
            read = _STOP_END.sub(" ", clause) if reported else clause
            if _excuse(read) or _held_in(_PARTS.split(clause), reported) or _held(clause, following, reported):
                return sentence
        last, before = _PARTS.split(clauses[-1])[-1], sentence
    return None


def _held_in(parts: list[str], reported: bool) -> bool:
    """Whether a part names the moving and the next one only holds the work (`_held`, with what was reported)."""
    return any(_held(part, after, reported) for part, after in itertools.pairwise(parts))


def quote(sentence: str) -> str:
    """The sentence for the answer: double quotes become single ones, at most `QUOTE_MAX` characters."""
    text = sentence.replace('"', "'")
    return text if len(text) <= QUOTE_MAX else text[: QUOTE_MAX - 1].rstrip() + "…"


# -- counts and the stored checks --------------------------------------------------------------------------------------


@dataclass
class Counts:
    """The cases found and the answers handed over since the daemon started (the metric reads `found`)."""

    found: int = 0
    answered: int = 0


def counts(context: Any) -> Counts:
    found = getattr(context, COUNTS_ATTRIBUTE, None)
    if not isinstance(found, Counts):
        found = Counts()
        setattr(context, COUNTS_ATTRIBUTE, found)
    return found


def found_total(context: Any, _dropped: int) -> int:
    """The metric `agent_runner_device_target_moved_idle_total` (`metrics.counters`)."""
    return counts(context).found


@dataclass(frozen=True)
class Stored:
    """The row of `runner.moved_target` (module docstring, "Which sessions")."""

    message_id: str
    final: bool
    answers: int
    pulls: str


async def stored(conn: AsyncConnection[Any], session_id: str) -> Stored | None:
    cur = await conn.execute(
        "SELECT message_id, final, answers, pulls FROM runner.moved_target WHERE session_id = %s", (session_id,)
    )
    row = await cur.fetchone()
    return None if row is None else Stored(str(row[0]), bool(row[1]), int(row[2]), str(row[3]))


async def store(env: SessionEnv, session_id: str, found: Stored, since: datetime | None) -> None:
    """The row of the session, with the start of the turn its check read (`since`, `settled`); `confirmed` when the
    row held the same final turn end under the same turn start already."""
    async with env.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.moved_target (session_id, message_id, final, answers, pulls, turn_start)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET message_id = EXCLUDED.message_id,"
            " final = EXCLUDED.final, answers = EXCLUDED.answers, pulls = EXCLUDED.pulls,"
            " updated_at = now(),"
            # the same final turn end read under a new turn start keeps its first one, so it never settles the new turn
            " turn_start = CASE WHEN runner.moved_target.final AND runner.moved_target.message_id = EXCLUDED.message_id"
            " THEN runner.moved_target.turn_start ELSE EXCLUDED.turn_start END,"
            " confirmed = EXCLUDED.final AND runner.moved_target.final"
            " AND runner.moved_target.message_id = EXCLUDED.message_id"
            " AND runner.moved_target.turn_start IS NOT DISTINCT FROM EXCLUDED.turn_start",
            (session_id, found.message_id, found.final, found.answers, found.pulls, since),
        )


# -- the structured signals --------------------------------------------------------------------------------------------

TURN_START = (
    "GREATEST(COALESCE(s.last_prompt_at, s.created_at),"
    " COALESCE((SELECT max(p.accepted_at) FROM runner.platform_prompt p WHERE p.session_id = s.id), s.created_at))"
)
"""The start of the session's last turn: its last accepted prompt of a person or of the platform."""


async def turn_start(conn: AsyncConnection[Any], session_id: str) -> datetime | None:
    """`TURN_START` of the session, read once per check and stored with its row (`store`)."""
    cur = await conn.execute(f"SELECT {TURN_START} FROM runner.session s WHERE s.id = %s", (session_id,))
    row = await cur.fetchone()
    return None if row is None else cast(datetime, row[0])


async def settled(conn: AsyncConnection[Any], session_id: str, since: datetime | None) -> bool:
    """Whether the last check of the session is final and was made in the same turn (its stored turn start equals
    `since`; two clocks and transactions are never compared), confirmed by a second check: its drafts need not be read
    again. One check alone does not settle: the runner may store a new prompt's acceptance (the turn start) before the
    session's state turns `working`, and a check between the two read the previous turn end under the new start - the
    next check sees the session working, or a newer turn end, and reads its drafts."""
    cur = await conn.execute(
        "SELECT final AND confirmed AND turn_start IS NOT DISTINCT FROM %s FROM runner.moved_target"
        " WHERE session_id = %s",
        (since, session_id),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


LEGITIMATE = (
    "SELECT EXISTS (SELECT 1 FROM runner.operation o WHERE o.task_id = s.task_id AND NOT o.state = ANY(%(refused)s)"
    " AND ((o.session_id = s.id AND o.type = ANY(%(asked)s)"
    " AND o.created_at >= COALESCE(s.last_prompt_at, s.created_at))"
    " OR ((o.type = 'task.complete' OR (o.type = 'review.verdict' AND o.params->>'outcome' = 'passed'))"
    f" AND o.state = 'succeeded' AND o.created_at >= {TURN_START})"
    " OR (o.type = 'test.run' AND o.state = ANY(%(running)s))))"
    " OR EXISTS (SELECT 1 FROM runner.session c WHERE c.parent_id = s.id AND c.ended_at IS NULL"
    " AND c.state = ANY(%(working)s))"
    " FROM runner.session s WHERE s.id = %(session)s"
)
"""Item 3: a person asked and not answered yet, finished work of the last turn (a completed task or a passing
verdict, also by a subagent of the task), a test run the task waits for (`operations.records.OPEN`), or a subagent at
work."""
UNANSWERED = (
    "SELECT EXISTS (SELECT 1 FROM runner.task_mode m JOIN runner.session s ON s.task_id = m.task_id"
    " WHERE s.id = %s AND m.turns->>'answer_turn_end' = 'false')"
)
"""Whether the hub's turn rules of a mode on for the session's task say the check answers no turn end
(`runner.task_mode.turns`, `answer_turn_end` false, `agent_hub.coordinator.turns`, ADR-1417 addendum of 2026-12-21):
in the coordinator mode the hub's next job continues the session, and an answer would start a turn that only holds
that job back (task 01a2977e, 2026-12-21 07:36Z). The case is still counted and reported; only the answer is left
out (`check`).
A task whose hand-back no job of the hub continues gets no turn rules from the hub (ADR-1417 addendum "The
hand-back"), so this reads no row for it and its case is answered."""


async def unanswered(env: SessionEnv, session_id: str) -> bool:
    """`UNANSWERED` of the session."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNANSWERED, (session_id,))
        row = await cur.fetchone()
    return row is not None and bool(row[0])


async def legitimate(env: SessionEnv, session_id: str) -> bool:
    """Whether the session waits for a person, a test run or a subagent, or finished work in its last turn (item 3)."""
    values = {
        "refused": list(REFUSED),
        "asked": list(ASKED),
        "running": list(op_records.OPEN),
        "working": list(WORKING),
        "session": session_id,
    }
    async with env.transaction() as conn:
        cur = await conn.execute(LEGITIMATE, values)
        row = await cur.fetchone()
    return row is not None and bool(row[0])


def state_of(pull: dict[str, Any]) -> str:
    """What GitHub says of one pull request (item 4): `NONE` (closed or merged), `CONFLICT`, `CLEAN` or `UNKNOWN`
    (GitHub does not know yet)."""
    if pull.get("state") != "open" or pull.get("merged") is True:
        return NONE
    if pull.get("mergeable") is False or pull.get("mergeable_state") == "dirty":
        return CONFLICT
    return CLEAN if pull.get("mergeable") is True else UNKNOWN


async def conflicted(
    client: GitHubClient | None,
    items: Iterable[Candidate],
    *,
    client_of: Callable[[str], Awaitable[GitHubClient]] | None = None,
) -> tuple[str, str]:
    """`(state, the pull requests without a conflict)` of the session's pull requests (item 4): `CONFLICT` when one
    conflicts; `UNKNOWN` when GitHub does not know one yet; `NONE` without an open one (a pull request GitHub refuses
    for good counts as none, `lasting`; a passing refusal is raised); `READY` when every open one is out of draft;
    `CLEAN` otherwise, with their names. Each pull request is read with `client`, or with the client of its repository
    (`client_of`: a company account's App reads with a token of exactly that repository, ADR-681 section 2)."""
    clean: list[str] = []
    ready, unknown = True, False
    for item in items:
        reader = cast(GitHubClient, client) if client_of is None else await client_of(item.repo)
        try:
            pull = await pulls.read_pull(reader, item.repo, item.number)
        except GitHubError as exc:
            if not lasting(exc):
                raise
            continue  # this pull request, or the access to it, is gone: nothing to work on
        found = state_of(pull)
        if found == CONFLICT:
            return CONFLICT, ""
        unknown = unknown or found == UNKNOWN
        if found == CLEAN:
            clean.append(f"pull request #{item.number} ({item.repo})")
            ready = ready and pull.get("draft") is False
    if unknown:
        return UNKNOWN, ""
    if not clean:
        return NONE, ""
    return (READY, "") if ready else (CLEAN, ", ".join(clean))


async def _github(deliverer: Any, session: LocalSession, items: list[Candidate]) -> tuple[str, str]:
    """`conflicted` with the identity the task's operations use (`stand_in.client_data`); `UNKNOWN` when it cannot be
    asked now."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        owner = await acting.writing_owner(env.context, conn, session)
    if owner is None:
        return UNKNOWN, ""
    caller = quota.CALLER.set(("keeper", session.id))
    try:
        operation, data, settings = await stand_in.client_data(env, session, owner)
        allowed = [item for item in items if settings.allows(item.repo)]
        async with contextlib.AsyncExitStack() as stack:
            opened: dict[str, GitHubClient] = {}

            async def client_of(repo: str) -> GitHubClient:
                """The client of one repository (`ops.on_repo` with a reading type: a company account's App reads with a
                read-only token of exactly that repository, ADR-681 section 2 - never the stand-in's push scope, the
                check only reads)."""
                if repo.lower() not in opened:
                    scoped = ops.identity_client(env.context, ops.on_repo(operation, repo, ops.READ_PULLS), data)
                    opened[repo.lower()] = await stack.enter_async_context(scoped)
                return opened[repo.lower()]

            for item in allowed:
                if (await client_of(item.repo)).low():
                    return UNKNOWN, ""  # background work leaves a low quota to the steps people wait for (HOT-52)
            return await conflicted(None, allowed, client_of=client_of)
    except (stand_in.Skip, ops.NotConnected, GitHubError, app.NotInstalled):
        return UNKNOWN, ""  # a company account's App not installed on a repository: GitHub cannot say (ADR-681)
    finally:
        quota.CALLER.reset(caller)


# -- one session -------------------------------------------------------------------------------------------------------


def answer_id(session: LocalSession, message_id: str) -> str:
    """The prompt ID of the answer to one turn end: the same for every hand-over of it."""
    seed = hashlib.sha256(f"moved_target:{session.id}:{message_id}".encode()).digest()[:10]
    return uuid7(int(session.created_at.timestamp() * 1000), seed)


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github moved_target {text}")


async def _turn(env: SessionEnv, session: LocalSession) -> tuple[str, str] | None:
    """`(message ID, final text)` of a turn that ended normally (items 1 and 2), else None; the turn end and the
    message are read in one pass over the session's drafts."""
    end: str | None = None
    message: str | None = None
    async with env.transaction() as conn:
        async with aclosing(results.drafts(conn, env.storage_key, session)) as items:
            async for kind, body in items:
                if end is None and kind == "session.hook" and body.get("event") in results.TURN_ENDS:
                    end = str(body["event"])
                if message is None and kind == "session.output":
                    message = str(body.get("message_id", ""))
                if end is not None and message is not None:
                    break
        if end != "Stop" or not message:
            return None
        return message, await results.final_text(conn, env.storage_key, session)


async def check(deliverer: Any, session_id: str, items: list[Candidate]) -> str | None:
    """One session (module docstring): `found` (answered), `waiting` (counted, the answer follows in a later tick),
    `unanswered` (counted and reported, no answer by the hub's turn rules, `UNANSWERED`), `exhausted`, `legitimate`,
    `conflict`, `ready`, `none`, `unknown` (asked again in a later tick), or None when its
    turn end was checked already or names no moved target branch. A final check of the last turn (`settled`) reads
    no drafts again."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        before = await stored(conn, session_id)
        since = await turn_start(conn, session_id)
        done = await settled(conn, session_id, since)
    if session is None or session.state not in ACTIVE or done:
        return None
    answers = 0 if before is None else before.answers
    turn = await _turn(env, session)
    if turn is None or (before is not None and before.message_id == turn[0] and before.final):
        # nothing to check in this turn: settled until the next one starts
        message = "" if turn is None else turn[0]
        await store(env, session_id, Stored(message, True, answers, "" if before is None else before.pulls), since)
        return None
    message, text = turn
    sentence = reason(text)
    if sentence is None:
        await store(env, session_id, Stored(message, True, 0, ""), since)
        return None
    if before is None or before.message_id != message:
        found = await _new_case(deliverer, session, message, items, answers, since=since)
        if found is not None:
            return found
        async with env.transaction() as conn:
            before = await stored(conn, session_id)
    assert before is not None  # the case is stored by `_new_case`
    return await _respond(deliverer, session, (message, sentence), before, since)


async def _respond(
    deliverer: Any, session: LocalSession, turn: tuple[str, str], before: Stored, since: datetime | None
) -> str:
    """A counted case of the turn end (`turn`: its message ID and sentence): `unanswered` where the hub's turn rules
    say so (`UNANSWERED`), else the answer handed over (`found`) or not yet (`waiting`)."""
    env: SessionEnv = deliverer.env
    message, sentence = turn
    if await unanswered(env, session.id):
        # counted and reported; the hub's next job continues the session (`UNANSWERED`)
        # (a task whose hand-back no hub job continues gets no turn rules: ADR-1417 addendum "The hand-back")
        await store(env, session.id, Stored(message, True, before.answers, before.pulls), since)
        _line(env, f"unanswered session_id={session.id}")
        return "unanswered"
    answer = ANSWER.format(quote=quote(sentence), pulls=before.pulls)
    if not await _answer(deliverer, session, answer_id(session, message), answer):
        _line(env, f"waiting session_id={session.id} answer={before.answers}")
        return "waiting"
    await store(env, session.id, Stored(message, True, before.answers, before.pulls), since)
    counts(env.context).answered += 1
    _line(env, f"found session_id={session.id} answer={before.answers}")
    return "found"


async def _new_case(
    deliverer: Any,
    session: LocalSession,
    message: str,
    items: list[Candidate],
    answers: int,
    *,
    since: datetime | None,
) -> str | None:
    """Items 3 and 4 for a turn end not checked before: the final outcome (stored), `unknown` (not stored), or None for
    a case - counted, reported and stored for its answer (`exhausted` when there are enough answers in a row)."""
    env: SessionEnv = deliverer.env
    if await legitimate(env, session.id):
        await store(env, session.id, Stored(message, True, 0, ""), since)
        return "legitimate"
    state, names = await _github(deliverer, session, items)
    if state != CLEAN:
        _line(env, f"left session_id={session.id} github={state}")
        if state != UNKNOWN:  # not final: the next tick asks GitHub again
            await store(env, session.id, Stored(message, True, 0, ""), since)
        return state
    answers += 1
    counts(env.context).found += 1
    await _report(env, session, answers)
    await store(env, session.id, Stored(message, answers > MAX_ANSWERS, answers, names), since)
    if answers > MAX_ANSWERS:
        _line(env, f"exhausted session_id={session.id} answers={answers - 1}")
        return "exhausted"
    return None


async def _report(env: SessionEnv, session: LocalSession, answers: int) -> None:
    alert = {
        "action": "runner.alert",
        "result": "ok",
        "task_id": session.task_id,
        "session_id": session.id,
        "target_kind": "session",
        "target_id": session.id,
        "detail": {"alert": ALERT, "value": answers},
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", alert)


async def _free(deliverer: Any, session_id: str) -> LocalSession | None:
    """The session when the answer may be handed over now: idle or suspended, no prompt of a person waiting for it
    (that prompt starts the next turn anyway) and no credit or model pause holding it."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
        waiting = await queue.open_rows(conn, session_id)
    if current is None or current.state not in ACTIVE or waiting or session_id in deliverer.wanted:
        return None
    return None if credit.deferred(env, current) else current


async def _answer(deliverer: Any, session: LocalSession, answer: str, text: str) -> bool:
    """Hand the answer to the session (module docstring, "What happens"); a suspended session is resumed for it first,
    without its lock, as for the conflict watch's notice. False when it was not handed over."""
    env: SessionEnv = deliverer.env
    current = await _free(deliverer, session.id)
    if current is None:
        return False
    if current.state == "suspended" and await deliverer.resumer.resume(current) != RESUMED:
        return False
    async with deliverer.lock(session.id):
        current = await _free(deliverer, session.id)
        row = None if current is None else await vm_running(env, current)
        return row is not None and await _register(env, row, session.id, answer, text)


async def _register(env: SessionEnv, row: Any, session_id: str, answer: str, text: str) -> bool:
    """The answer stored with the person of the last turn and registered with the guest (under the session's lock)."""
    async with env.transaction() as conn:
        await acting.continue_turn(env.context, conn, session_id=session_id, prompt_id=answer, cause=CAUSE)
    try:
        async with await env.client(row) as guest:
            await speaker.register(
                env, guest, vm_id=row.id, session_id=session_id, prompt_id=answer, text=text, line=LINE
            )
    except GuestRefused as refused:
        if refused.error == "state_conflict" and await _accepted(env, answer):
            return True  # the guest accepted this prompt already (a repeated hand-over)
        if refused.error == "state_conflict":  # or its session is stopped: the next tick sees the session's state
            _line(env, f"answer_failed session_id={session_id} code={refused.code}")
            return False
        async with env.transaction() as conn:  # refused: never registered, its row goes
            await conn.execute("DELETE FROM runner.platform_prompt WHERE prompt_id = %s", (answer,))
        _line(env, f"answer_failed session_id={session_id} code={refused.code}")
        return False
    except (GuestError, RunnerError) as exc:
        # the guest may hold it: the row stays, and the next hand-over registers the same prompt again
        _line(env, f"answer_failed session_id={session_id} code={exc.code}")
        return False
    return True


async def _accepted(env: SessionEnv, answer: str) -> bool:
    """Whether the guest accepted the answer (`runner.platform_prompt.accepted_at`)."""
    async with env.transaction() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s AND accepted_at IS NOT NULL", (answer,)
        )
        return await cur.fetchone() is not None


CANDIDATES = (
    "SELECT DISTINCT ON (m.id, lower(o.params->>'repo'), (o.result->>'number')::int) m.id::text, o.params->>'repo',"
    " (o.result->>'number')::int FROM runner.operation o JOIN LATERAL (SELECT s.id FROM runner.session s"
    " WHERE s.task_id = o.task_id AND s.depth = 0 AND s.ended_at IS NULL ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1) m ON true WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND jsonb_typeof(o.result->'number') = 'number'"
    " ORDER BY m.id, lower(o.params->>'repo'), (o.result->>'number')::int, o.created_at DESC"
)
"""Every pull request a task opened on this device (`github.create_pull_request` succeeded), also from a fork - the
check only reads what GitHub says of the pull request in the original repository -, with the task's newest live main
session (the branch keeper's candidates and its fork candidates before ADR-1316 P9a)."""


async def run_once(deliverer: Any) -> None:
    """Every candidate session once (module docstring); a failure ends only that session's check, which the next tick
    repeats."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        cur = await conn.execute(CANDIDATES)
        found = [Candidate(str(row[0]), str(row[1]), int(row[2])) for row in await cur.fetchall()]
    by_session: dict[str, list[Candidate]] = {}
    for item in found:
        by_session.setdefault(item.session_id, []).append(item)
    for session_id, items in by_session.items():
        try:
            await check(deliverer, session_id, items)
        except Exception as exc:  # any failure: this session only, the others go on
            _line(env, f"failed session_id={session_id} error={type(exc).__name__}")
