"""A moved target branch is never a reason to wait (ADR-497): the platform answers a session that ends its turn with
it as the reason.

On 2026-12-02, with more than thirty open pull requests, `develop` moved every few minutes and sessions stopped for
that reason: a finished change did not run its suite "until develop stops moving", others merged `develop` again at
every move and went idle with "develop moved again, merged, not tested". The session rules (`images/harness/RULES.md`,
"A moved target branch is never a reason to wait") forbid it; this check catches the case when it happens anyway.

**Which sessions** (`run_once`, in the branch keeper's tick, `keeper.TICK_S`): the main sessions of the keeper's
candidates (`keeper.candidates`: a task with a pull request it opened on this device, not from a fork), each once per
turn end - a session whose prompt count (`keeper._marker`) is the one checked before is left alone (`Checked`, in
memory: a restart of the daemon checks the last turn of every idle session once more).

**Detection** - structured signals first, the session's text only as narrow as possible:

1. the session is `idle` and its last turn ended normally (`subagents.results.turn_end` is `Stop`; a `StopFailure`
   is `model.retry`'s);
2. its final text (`subagents.results.final_text`) has a sentence that names the target branch moving (or standing
   still) together with waiting, deferring or not testing, or that waits for a "final state" (`reason`, the patterns
   `MOVED`, `HOLD`, `STILL`, `FINAL`; English and German);
3. the turn asked no person and finished nothing (no `human.question`, `human.approval`, `person.request` or
   `task.complete` of the session since its last prompt of a person, `LEGITIMATE`): a real question, a request to a
   colleague and finished work are legitimate ends;
4. GitHub reports no conflict for any open pull request of the session (`conflicted`: `mergeable` false or
   `mergeable_state` `dirty` is a conflict being resolved, which is legitimate; a closed or merged pull request has
   nothing to work on; `mergeable` still unknown leaves the session alone - the next turn end is checked again).

**What happens**: every case found is counted (`Counts.found`, metric `agent_runner_device_target_moved_idle_total`)
and reported as outbox audit `runner.alert` `{alert: "target_moved_idle", value: <answers in a row>}` with the task
and the session, which the people of the workgroup see in its audit; the log line `runner.github moved_target found`
names the session. The session then gets the platform's answer `ANSWER` (sender line `speaker.PLATFORM_RULE`, stored
with the person of its last turn, `credentials.acting.continuation`, cause `branch`), under the deliverer's lock and
only while no prompt of a person waits for it (that prompt starts the next turn anyway). At most `MAX_ANSWERS` answers
in a row per session (`Checked.answers`, reset by a turn end that is not such a case): after that the case is still
counted and reported (`exhausted` in the log), so a session that does not follow the rule cannot be woken forever.

**Limits** (ADR-497): the text check reads only sentences that name the target branch, its moving or a final state;
a session that stops for that reason without saying so, or says it in other words, is not caught. Subagent sessions
are not checked (their parent reads their result and is checked when it ends its turn). A session that is suspended
before the next tick is not resumed for the answer.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import keeper, ops, pulls, quota
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import results

ALERT = "target_moved_idle"
MAX_ANSWERS = 2
CHECKED_ATTRIBUTE = "github_moved_target_checked"
COUNTS_ATTRIBUTE = "github_moved_target_counts"
LINE = speaker.check(speaker.PLATFORM_RULE)
CAUSE = "branch"
"""The cause of its `runner.platform_prompt` row: an answer about the pull request's branch, like the keeper's notice."""
LEGITIMATE = ("human.question", "human.approval", "person.request", "task.complete")
QUOTE_MAX = 300
ANSWER = (
    "Your last turn ended with the target branch of your pull request as the reason to wait, pause or leave work for"
    ' later: "{quote}". That is never a reason. The rule: a moved target branch is never a reason to wait, to pause, to'
    " defer tests or reviews or to leave work unfinished; the target is merged in only when GitHub reports a conflict"
    ' or the owner orders it; "final state" always means the state of your own change. GitHub reports no conflict for'
    " {pulls}, so nothing is to be done about the target branch. Continue now with the next open step of your task on"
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
MOVED = re.compile(
    _TARGET + r"\W+(?:\w+\W+){0,4}?(?:moved|moves|moving|changed|changes|advanced|advances|bewegt|bewegen|"
    r"weitergezogen|geändert)\b"
)
"""The target branch named next to its moving (a few words apart: "develop has moved again", "develop hat sich
bewegt")."""
STILL = re.compile(
    _TARGET + r"\W+(?:\w+\W+){0,4}?(?:stops?\s+moving|stopped\s+moving|stands?\s+still|settles|is\s+stable|"
    r"steht\s+still|stillsteht|zur\s+ruhe\s+kommt|nicht\s+mehr\s+bewegt|stabil\s+ist)"
)
"""The target branch standing still: waiting for that is the excuse itself."""
HOLD = re.compile(
    r"\b(?:wait|waits|waiting|waited|until|defer|defers|deferred|postpone|postponed|pause|paused|later|hold\s+off|"
    r"not\s+(?:yet\s+)?(?:tested|run|reviewed)|untested|warte|warten|wartet|sobald|erst\s+wenn|später|pausier\w*|"
    r"zurückgestellt|aufgeschoben|nicht\s+getestet|ungetestet)\b"
)
"""Waiting, deferring or leaving tests undone."""
FINAL = re.compile(
    r"\b(?:wait|waits|waiting|until|warte|warten|wartet|erst)\b\W+(?:\w+\W+){0,4}?(?:final\s+state|final\s+head|"
    r"endstand|endzustand|fertigen\s+stand)"
)
"""Waiting for a "final state" (the session's own change decides it, never the target branch)."""
_SENTENCES = re.compile(r"(?<=[.!?])\s+|\n+")


def reason(text: str) -> str | None:
    """The first sentence of `text` that names a moved target branch as the reason to wait (module docstring, item 2),
    as written; None when there is none."""
    for raw in _SENTENCES.split(text):
        sentence = " ".join(raw.split())
        folded = sentence.casefold()
        if STILL.search(folded) or FINAL.search(folded) or (MOVED.search(folded) and HOLD.search(folded)):
            return sentence
    return None


def quote(sentence: str) -> str:
    """The sentence for the answer: double quotes become single ones, at most `QUOTE_MAX` characters."""
    text = sentence.replace('"', "'")
    return text if len(text) <= QUOTE_MAX else text[: QUOTE_MAX - 1].rstrip() + "…"


# -- memory -------------------------------------------------------------------------------------------------------------


@dataclass
class Counts:
    """The cases found and the answers handed over since the daemon started (the metric reads `found`)."""

    found: int = 0
    answered: int = 0


@dataclass
class Checked:
    """Per session: the prompt count of the turn end checked last and the answers in a row."""

    markers: dict[str, int] = field(default_factory=dict)
    answers: dict[str, int] = field(default_factory=dict)


def counts(context: Any) -> Counts:
    found = getattr(context, COUNTS_ATTRIBUTE, None)
    if not isinstance(found, Counts):
        found = Counts()
        setattr(context, COUNTS_ATTRIBUTE, found)
    return found


def checked(context: Any) -> Checked:
    found = getattr(context, CHECKED_ATTRIBUTE, None)
    if not isinstance(found, Checked):
        found = Checked()
        setattr(context, CHECKED_ATTRIBUTE, found)
    return found


def found_total(context: Any, _dropped: int) -> int:
    """The metric `agent_runner_device_target_moved_idle_total` (`metrics.counters`)."""
    return counts(context).found


# -- the structured signals ---------------------------------------------------------------------------------------------


async def legitimate(env: SessionEnv, session_id: str) -> bool:
    """Whether the session asked a person or finished its task since its last prompt of a person (item 3)."""
    async with env.transaction() as conn:
        cur = await conn.execute(
            "SELECT 1 FROM runner.operation o JOIN runner.session s ON s.id = o.session_id WHERE o.session_id = %s"
            " AND o.type = ANY(%s) AND o.created_at >= COALESCE(s.last_prompt_at, s.created_at) LIMIT 1",
            (session_id, list(LEGITIMATE)),
        )
        return await cur.fetchone() is not None


def conflict_of(pull: dict[str, Any]) -> bool | None:
    """What GitHub says of one pull request: True for a conflict, False for none, None when it is closed, merged or
    GitHub does not know yet (item 4)."""
    if pull.get("state") != "open" or pull.get("merged") is True:
        return None
    if pull.get("mergeable") is False or pull.get("mergeable_state") == "dirty":
        return True
    return False if pull.get("mergeable") is True else None


async def conflicted(client: GitHubClient, items: Iterable[keeper.Candidate]) -> tuple[bool | None, list[str]]:
    """`(any conflict, the pull requests without one)`: True when one conflicts; False when at least one open pull
    request has none and none conflicts; None when GitHub names no open pull request without conflict."""
    clean: list[str] = []
    for item in items:
        found = conflict_of(await pulls.read_pull(client, item.repo, item.number))
        if found is True:
            return True, []
        if found is False:
            clean.append(f"pull request #{item.number} ({item.repo})")
    return (False, clean) if clean else (None, [])


# -- one session ----------------------------------------------------------------------------------------------------------


def answer_id(session_id: str, marker: int, at: datetime) -> str:
    """The ID of the answer to one turn end (`marker`), stamped with the time it is handed over."""
    seed = hashlib.sha256(f"moved_target:{session_id}:{marker}".encode()).digest()[:10]
    return uuid7(int(at.timestamp() * 1000), seed)


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github moved_target {text}")


async def _text(env: SessionEnv, session: LocalSession) -> str | None:
    """The final text of a turn that ended normally, else None (items 1 and 2)."""
    async with env.transaction() as conn:
        if await results.turn_end(conn, env.storage_key, session) != "Stop":
            return None
        return await results.final_text(conn, env.storage_key, session)


async def _github(deliverer: Any, session: LocalSession, items: list[keeper.Candidate]) -> tuple[bool | None, list[str]]:
    """`conflicted` with the identity the keeper uses for the session; `(None, [])` when it cannot be asked."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        actor = await acting.turn_actor(conn, session.id)
    if actor is None:
        return None, []
    caller = quota.CALLER.set(("keeper", session.id))
    try:
        operation, data, settings = await keeper._client_data(env, session, actor)
        allowed = [item for item in items if settings.allows(item.repo)]
        async with ops.identity_client(env.context, operation, data) as client:
            return await conflicted(client, allowed)
    except (keeper.Skip, ops.NotConnected, GitHubError):
        return None, []
    finally:
        quota.CALLER.reset(caller)


async def check(deliverer: Any, session_id: str, items: list[keeper.Candidate]) -> str | None:
    """One session (module docstring): `found`, `exhausted`, `legitimate`, `conflict`, `unknown`, or None when its
    turn end was checked already or names no moved target branch."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or session.state != "idle":
        return None
    marker = await keeper._marker(env, session_id)
    memory = checked(env.context)
    if memory.markers.get(session_id) == marker:
        return None
    memory.markers[session_id] = marker
    text = await _text(env, session)
    sentence = None if text is None else reason(text)
    if sentence is None:
        memory.answers.pop(session_id, None)
        return None
    if await legitimate(env, session_id):
        return "legitimate"
    conflict, clean = await _github(deliverer, session, items)
    if conflict is not False:
        _line(env, f"left session_id={session_id} conflict={'yes' if conflict else 'unknown'}")
        return "conflict" if conflict else "unknown"
    row = counts(env.context)
    row.found += 1
    answers = memory.answers.get(session_id, 0) + 1
    memory.answers[session_id] = answers
    await _report(env, session, answers)
    if answers > MAX_ANSWERS:
        _line(env, f"exhausted session_id={session_id} answers={answers - 1}")
        return "exhausted"
    if await _answer(deliverer, session, marker, ANSWER.format(quote=quote(sentence), pulls=", ".join(clean))):
        row.answered += 1
    _line(env, f"found session_id={session_id} answer={answers}")
    return "found"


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


async def _answer(deliverer: Any, session: LocalSession, marker: int, text: str) -> bool:
    """Hand the answer to the session under its lock, only while it is idle, no prompt of a person waits and no credit
    or model pause holds it; False when it was not handed over."""
    env: SessionEnv = deliverer.env
    async with deliverer.lock(session.id):
        async with env.transaction() as conn:
            current = await records.get(conn, session.id)
            waiting = await queue.open_rows(conn, session.id)
        if current is None or current.state != "idle" or waiting or session.id in deliverer.wanted:
            return False
        if credit.deferred(env, current):
            return False
        row = await vm_running(env, current)
        if row is None:
            return False
        answer = answer_id(session.id, marker, datetime.fromtimestamp(env.wall(), UTC))
        async with env.transaction() as conn:
            actor = await acting.turn_actor(conn, session.id)
            await acting.continuation(conn, session_id=session.id, prompt_id=answer, actor_id=actor, cause=CAUSE)
        try:
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session.id, prompt_id=answer, text=text, line=LINE
                )
        except (GuestError, RunnerError) as exc:
            _line(env, f"answer_failed session_id={session.id} code={exc.code}")
            return False
    return True


__all__ = ["check", "reason", "run_once"]


async def run_once(deliverer: Any) -> None:
    """Every candidate session once (module docstring); a failure ends only that session's check."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await keeper.candidates(conn)
    by_session: dict[str, list[keeper.Candidate]] = {}
    for item in found:
        by_session.setdefault(item.session_id, []).append(item)
    for session_id, items in by_session.items():
        try:
            await check(deliverer, session_id, items)
        except Exception as exc:  # any failure: this session only, the others go on
            _line(env, f"failed session_id={session_id} error={type(exc).__name__}")
