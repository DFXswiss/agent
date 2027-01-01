"""Stalled tasks: an idle task whose agent announced further work of its own and then ended its turn (DFXswiss/agent
#1258: such a task is surfaced, never left to look done).

Nothing here is decided by a device (CONTRIBUTING "A device decides nothing", ADR-820): the person's own client reads
the task's chat, which only it can open, and names the category `stalled` in `task overview` and `task list`. The hub's
attention records stay as they are, and so does every other category.

A task is `stalled` when all of these hold:

1. its state is `idle` and its main session is `idle` or `suspended` (`IDLE_MAIN`; without a main session never);
2. the hub's attention record names one of the situations `CANDIDATES` (`result`: the agent ended its turn and nothing
   is open; `merge`: its pull requests wait for a person's merge; `pull`: one of them lacks something else) or there is
   no record (an older hub) - never a question, an approval, a task assigned to a person, another decision, a quota
   pause or work the platform continues by itself;
3. nothing waits for a person: no `human.question`, `human.approval` or `person.request` of the task that is not final,
   no question or approval the hub keeps open (`tasks.asks_person`), and no task a `person.request` of the task
   captured (its verified `operation.result` names it, ADR-351) that is not closed yet;
4. and an own operation of the task is not final (`OPEN_STATES`) - reason `operation` -, or the newest text of the
   main session announces further work of its own in its closing lines (`announced`: the English and German phrases of
   `ANNOUNCES`, and those of `ANNOUNCES_OWN_SUBJECT` such as "once ... passes" only in a sentence with a first-person
   subject; a wait on the reader - "when you are ready", "sobald du ..." - is none: the reader is you/your, du,
   dein..., euch, euer..., and Sie, Ihnen, Ihr... only capitalised (`_YOU`, `_DU`), never a lowercase "ihr" or "sie",
   which also mean its, their or they) - reason `announced`, with the line it `said`.

A subagent is no reason: an idle task never has a working subagent (`agent_hub.sessions.derive`: a working subagent
makes the task `working`), and an idle subagent left over is no further work of the agent.

The next step of a stalled task is a prompt (`NEXT`). The checks run only for `--overview stalled` (a plain list or
overview reads nothing more and carries no `stalled` fields). A check reads the task's row (`GET /v1/tasks/{task}`), its
newest operations (`GET /v1/tasks/{task}/operations`) and the main session's newest output; one list checks at most
`CHECK_MAX` candidates in the list's order (`--order`: the newest activity first by default) (`Checker`) and says so
(`stalled_complete` false) when it left one unchecked - past the bound, or because a read of its check failed
(`PlatformError`: 404, 429, 5xx, `response_invalid`), which never breaks the list.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, pull
from agent_platform.hub import segment
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.state import WG

STALLED = "stalled"
"""The category of `task overview|list --overview stalled` and the field of a stalled row."""
CANDIDATES = ("result", "merge", "pull")
"""The hub's situations of an idle task that may be stalled (module docstring, rule 2)."""
IDLE_MAIN = ("idle", "suspended")
ASKING = ("human.question", "human.approval", "person.request")  # the first two: asked before ADR-2911
OPEN_STATES = ("received", "accepted", "executing")
"""The operation states that are not final (an operation that waits for the GitHub quota is `executing`)."""
OPERATIONS_LIMIT = 50
CHECK_MAX = 20
"""Candidates one list checks at most (three reads each, four with a `person.request`)."""
CLOSING_LINES = 3
"""The closing lines of the newest text the phrases are looked for in."""
NEXT = "agent-platform task prompt --task {task} --text 'continue'"

_YOU = r"(?:you|your|yours)\b"
"""The reader in English ("you", "your", also "you're" and "you've")."""
_DU = (
    r"(?:du|dich|dir|dein|deine|deinen|deinem|deiner|deines|euch|euer|eure|euren|eurem|eurer"
    r"|(?-i:Sie|Ihnen|Ihr|Ihre|Ihren|Ihrem|Ihrer|Ihres))\b"
)
"""The reader in German; the polite forms only capitalised, and no lowercase "ihr" (also "its"/"their"), so "sobald
sie grün sind" (the checks) and "sobald ihr Lauf durch ist" stay own work."""
_TRIGGERS = r"(?:once|when|after|as soon as|then)"
_TRIGGERS_DE = r"(?:sobald|wenn|nachdem|dann)"
_NOT_READER = rf"(?!\s+{_YOU})"
"""No match when the trigger word is followed by the reader ("when you are ready"): a wait on the reader is no
further own work."""
_NOT_READER_DE = rf"(?!\s+{_DU})"
_NO_READER_WAIT = rf"(?![^.!?\n]{{0,40}}?\b{_TRIGGERS}\s+{_YOU})"
"""No match when the rest of the sentence waits on the reader ("I'll continue when you are ready")."""
_NO_READER_WAIT_DE = rf"(?![^.!?\n]{{0,40}}?\b{_TRIGGERS_DE}\s+{_DU})"
_ANNOUNCES = (
    # English: "I'll continue once ...", "I will post the comment, then ...", "I'm waiting for", "waiting for"
    r"\b(?:i'?ll|i will|i'm going to|i am going to)\s+(?:\S+\s+){0,8}?(?:once|when|after|as soon as)\b" + _NOT_READER,
    r"\b(?:i'?ll|i will)\s+(?:\S+\s+){0,8}?then\b" + _NOT_READER,
    r"\bthen\s+i(?:'ll| will)\b",
    r"\b(?:i'?ll|i will)\s+(?:continue|resume|proceed|follow up|report back|check back|come back|get back)\b"
    + _NO_READER_WAIT,
    r"\b(?:i'?m|i am)\s+waiting\s+for\b" + _NOT_READER,
    r"^\s*waiting\s+for\b" + _NOT_READER,  # the agent's own elliptic status line
    # German: "danach ... ich", "ich warte auf", "ich mache ... weiter"
    r"\bdanach\s+(?:\S+\s+){0,3}?(?:ich|werde)\b",
    r"\bich\s+warte\s+(?:noch\s+)?auf\b" + _NOT_READER_DE,
    r"\bich\s+(?:mache|fahre|arbeite)\s+(?:\S+\s+){0,4}?weiter\b" + _NO_READER_WAIT_DE,
    r"\bich\s+werde\s+(?:\S+\s+){0,8}?(?:dann|sobald|wenn|nachdem)\b" + _NOT_READER_DE,
    r"\bich\s+melde\s+mich\b" + _NO_READER_WAIT_DE,
)
_ANNOUNCES_OWN_SUBJECT = (
    # "once the checks finish, I ...", "still waiting for", "sobald ... fertig": only with a first-person subject
    r"\b(?:once|as soon as)\b" + _NOT_READER + r"[^.!?\n]{0,80}?\b(?:finish(?:es|ed)?|completes?|completed|is done|are"
    r" done|is ready|are ready|pass(?:es)?|is green|are green|arrives?|lands?|is merged|returns?|ends?)\b",
    r"\b(?:still|now)\s+waiting\s+for\b" + _NOT_READER,
    r"\bsobald\b" + _NOT_READER_DE + r"[^.!?\n]{0,80}?\b(?:fertig|durch|abgeschlossen|grün|bereit|da|gemergt|vorliegt"
    r"|vorliegen|beendet)\b",
)
ANNOUNCES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in _ANNOUNCES)
"""The phrases of further own work (English and German), matched case-insensitively per closing line."""
ANNOUNCES_OWN_SUBJECT = tuple(re.compile(pattern, re.IGNORECASE) for pattern in _ANNOUNCES_OWN_SUBJECT)
"""The phrases that name no subject of their own ("once the checks finish", "sobald ... grün"): they announce further
own work only in a sentence with a first-person subject (`FIRST_PERSON`), so "Auto-merge merges it once Review 2
passes." is none."""
FIRST_PERSON = re.compile(r"\b(?:i|i'll|i will|we|we'll|we will|ich|wir)\b", re.IGNORECASE)
"""A first-person subject (English and German) - the agent itself."""
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _announces(words: str) -> bool:
    """Whether one closing line announces further own work (`ANNOUNCES`, or `ANNOUNCES_OWN_SUBJECT` in a sentence
    with a first-person subject)."""
    if any(pattern.search(words) for pattern in ANNOUNCES):
        return True
    return any(
        FIRST_PERSON.search(sentence) is not None and any(pattern.search(sentence) for pattern in ANNOUNCES_OWN_SUBJECT)
        for sentence in _SENTENCE_END.split(words)
    )


def announced(text: str | None) -> str | None:
    """The closing line of `text` that announces further work of the agent itself (`_announces`), None without one.
    Only the last `CLOSING_LINES` non-empty lines count: a plan early in a long answer is no announcement."""
    if not text:
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines[-CLOSING_LINES:]):
        # a list item or a quote counts with its words, not its markers
        words = line.lstrip("#>*-+ ").replace(chr(0x2019), "'")  # a typographic apostrophe counts as "'"
        if _announces(words):
            return line
    return None


def candidate(row: dict[str, Any]) -> bool:
    """Whether a task row of the hub's list (with its `attention`) may be stalled (module docstring, rules 1-2)."""
    if row.get("state") != "idle":
        return False
    record = row.get("attention")
    return not isinstance(record, dict) or record.get("situation") in CANDIDATES


def _operations(account: Account, task: str) -> list[dict[str, Any]]:
    """The task's newest operations (another task's row the hub slipped in is left out)."""
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/operations?{urlencode({'limit': OPERATIONS_LIMIT})}")
    items = answer.get("operations")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("task_id") == task]


def _requested_task(account: Account, org: str, wg: str, operation: str) -> str | None:
    """The task a succeeded `person.request` captured: `result.task_id` of its verified `operation.result`."""
    items, _last = pull(account, wg, {"ref": operation, "kinds": "operation.result"})
    events, _skipped = open_all(account, org, (WG, wg), items)
    for event in events:
        body = event.get("body")
        result = body.get("result") if isinstance(body, dict) and event.get("ref") == operation else None
        found = result.get("task_id") if isinstance(result, dict) else None
        if isinstance(found, str) and is_uuid7(found):
            return found
    return None


def _person_open(account: Account, org: str, wg: str, operations: Iterable[dict[str, Any]]) -> bool:
    """Whether a task a `person.request` of the task captured is not closed yet (rule 3)."""
    from agent_platform.tasks import task_answer  # noqa: PLC0415 - tasks imports sessions, which imports this

    for item in operations:
        if item.get("type") != "person.request" or item.get("state") != "succeeded":
            continue
        requested = _requested_task(account, org, wg, str(item.get("operation_id")))
        if requested is None:
            continue
        try:
            state = task_answer(account, requested)["task"].get("state")
        except PlatformError as error:
            refusals.not_read("requested_task", error, task_id=requested)
            continue  # a task the reader cannot read holds nothing
        if state != "closed":
            return True
    return False


def check(account: Account, org: str, wg: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """`{reason, said?, next}` of a stalled task (module docstring), None for one that is not."""
    from agent_platform.tasks import asks_person, main_answer, main_session, task_answer  # noqa: PLC0415 - as above

    task = row.get("task_id")
    if not candidate(row) or not isinstance(task, str) or not is_uuid7(task):
        return None
    answer = task_answer(account, task)
    main = main_session(answer)
    idle = answer["task"].get("state") == "idle" and main is not None and main.get("state") in IDLE_MAIN
    if not idle or asks_person(answer):
        return None
    operations = _operations(account, task)
    asking = any(item.get("type") in ASKING and item.get("state") in OPEN_STATES for item in operations)
    if asking or _person_open(account, org, wg, operations):
        return None
    step = NEXT.format(task=task)
    if any(item.get("state") in OPEN_STATES for item in operations):
        return {"reason": "operation", "next": step}
    said = announced(main_answer(account, (org, wg, task), answer))
    return None if said is None else {"reason": "announced", "said": said, "next": step}


@dataclass
class Checker:
    """The checks of one list: each candidate once, at most `CHECK_MAX` of them; `complete` false once a candidate
    was left unchecked, `found` the stalled tasks."""

    account: Account
    complete: bool = True
    found: dict[str, dict[str, Any]] = field(default_factory=dict)
    seen: dict[str, dict[str, Any] | None] = field(default_factory=dict)

    def of(self, org: str, wg: str, row: dict[str, Any]) -> dict[str, Any] | None:
        """The row's `stalled` (None: not stalled, or left unchecked past the bound)."""
        task = str(row.get("task_id"))
        if not candidate(row):
            return None
        if task in self.seen:
            return self.seen[task]
        if len(self.seen) >= CHECK_MAX:
            self.complete = False
            return None
        try:
            found = check(self.account, org, wg, row)
        except PlatformError as error:
            refusals.not_read("stalled", error, task_id=task)
            # a read the hub refused or answered badly (404, 429, 5xx, `response_invalid`) leaves this task unchecked;
            # the list itself stays whole
            self.seen[task] = None
            self.complete = False
            return None
        self.seen[task] = found
        if found is not None:
            self.found[task] = found
        return found

    def counts(self) -> dict[str, Any]:
        """`stalled` (the stalled tasks found) and `stalled_complete` of a list's answer."""
        return {STALLED: len(self.found), "stalled_complete": self.complete}
