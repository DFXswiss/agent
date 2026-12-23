"""Fetch, hand-over and outcome of the hub's notices (package docstring)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.github import events
from agent_runner.modes import drivers
from agent_runner.prompts import speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import instruction_waits
from agent_runner.sessions import records
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/notices"
ATTRIBUTE = "hub_notices"
WAKE_ATTRIBUTE = "hub_notices_wake"
CAUSES = {
    "monitor": "monitor",
    "coordinator": "mode",
    "pull": "mode",
    "supervision": "branch",
    "moved_target": "branch",
    "early_stop": "branch",
}
"""The kinds this device hands, each with the cause of its stored platform prompt (a job of the working mode
`coordinator` is a mode's prompt, as a driver's wake; so is a notice of the guard of open pull requests, ADR-1517; a
wake of the hub's supervision of a task's pull requests is a notice about its branches, as the conflict watch's,
ADR-1490; so is the hub's answer of the moved-target check, ADR-1316 P9b, as the runner's own answer was before, and
the hub's continuation of an early stop, #2194, which continues the same instruction as that answer does)."""
REPORT_UNLISTED = frozenset({"moved_target", "early_stop"})
"""The kinds whose `delivered` is reported until the hub took it, also once the hub no longer lists the notice: the
hub lists a moved-target answer only while its session has ended its turn, so after the session took the prompt a
lost report (a `503` of the hub's audit lock, a transport error) would never reach the hub: the session's audit would
lack the delivery, and the hub's bound of two answers in a row would hold a next case for `DELIVERY_HOLD_MAX` before it
counts the answer anyway (ADR-497, `agent_hub.movedtarget.store.answers_in_row`). The hub's continuation of an early
stop (#2194) is listed the same way, so its delivery reaches the session's audit as well. Every other kind is
forgotten with its listing, as before."""
TURN_BOUND = frozenset({"moved_target", "early_stop"})
"""The kinds that answer the end of one turn (the hub's moved-target answer, ADR-1316 P9b, and its continuation of an
early stop, #2194): handed only while the
session still rests at a turn's end - its record `idle` or `suspended` and no instruction of a person waiting for it
(`prompts.wake.instruction_waits`) - else `held`. The wake of the working modes would hand a waiting person's
instruction first and then the notice anyway (`modes.drivers.deliver`), so an answer to a turn the person's prompt
already followed would reach the session after that prompt; held instead, the hub stops listing it once it learns of
the new turn (Review 2 of b188234). The continuation of an early stop is handed more narrowly still (`IDLE_ONLY`)."""
RESTING = frozenset({"idle", "suspended"})
IDLE_ONLY = frozenset({"early_stop"})
"""The kinds of `TURN_BOUND` handed only to a session that is `idle` - never resumed from `suspended` for it - and only
while, under the session's delivery lock, it is still idle at the very turn the notice answers: the turn the hub's case
names (`Notice.turn`, the runner's count of the session's turns, #2310) is still its newest, and no instruction of a
person waits, also none handed to the guest and not accepted yet (`at_turn`): the hub's continuation of an early stop
(#2194, Review 2 at 60f3a92 and Review 2 of #2194 finding 1). A paused session is the hub's `paused`, never continued;
a newer turn makes the continuation obsolete (`held`, the hub stops listing it)."""
UNREPORTED_TRIES = 30
"""How many fetches a handed notice of `REPORT_UNLISTED` is reported again after the hub no longer lists it, while the
hub keeps refusing it with another answer than `404`: about an hour at the tick of `events.TICK_S`; then it is given up
(`report_given_up`), so `Memory.unreported` stays bounded (the hub counts the answer as delivered after its own hold,
`agent_hub.movedtarget.store.DELIVERY_HOLD_MAX`)."""
DELIVERED, HELD = "delivered", "held"
REGISTERED = "registered"
"""Not an outcome the hub learns: the continuation of an early stop went to a guest of
`guest_features.CONTINUATION_TURN` with its turn (#2335, Review 2 of #2310 finding 1), and only the guest's acceptance
decides it (`settled`); until then nothing is reported."""
TEXT_MAX = 16_384
TURN_MAX = 2_147_483_647
"""The largest `turn` of a notice (`contracts/api/device-notices.response.json`)."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class Notice:
    """One notice of `GET /v1/device/notices` (`notice_of`)."""

    id: str
    kind: str
    session_id: str
    prompt_id: str
    text: str
    line: str
    covers: tuple[str, ...]
    turn: int | None = None
    """Only a notice of the kind `early_stop` whose case names it (#2310): the turn the continuation answers, in this
    runner's count of the session's turns (`records.turn_of`); None when the hub names none."""

    @property
    def key(self) -> tuple[str, str]:
        """The notice with the session it is listed for: what the daemon keeps of it is kept per session."""
        return self.id, self.session_id


Key = tuple[str, str]
"""A notice and the session the hub listed it for (`Notice.key`)."""


@dataclass
class Memory:
    """What the fetches of this daemon keep between rounds, only for the notices the hub lists."""

    reported: dict[Key, str] = field(default_factory=dict)
    """Notice and session -> the outcome the hub took: the same outcome is not reported twice for the same session; a
    notice the hub lists for another session is handed and reported anew."""
    delivered: set[Key] = field(default_factory=set)
    """Notices and sessions handed whose `delivered` the hub has not taken yet: reported again, not handed again."""
    unreported: dict[Key, Notice] = field(default_factory=dict)
    """The handed notices of `REPORT_UNLISTED` whose `delivered` the hub has not taken yet, kept also after the hub no
    longer lists them, and reported with every fetch until the hub takes it or answers `404` (`report`), at most
    `UNREPORTED_TRIES` fetches after the listing ended (`tries`)."""
    tries: dict[Key, int] = field(default_factory=dict)
    """Notice and session -> the fetches its `delivered` was reported again after the hub no longer listed it."""
    registered: dict[Key, Notice] = field(default_factory=dict)
    """The continuations registered with their turn (`REGISTERED`) whose outcome is not settled yet, kept also after the
    hub no longer lists them, at most `UNREPORTED_TRIES` fetches after that (`tries`)."""
    not_before: dict[Key, float] = field(default_factory=dict)
    """Notice and session -> the time of the daemon's loop before which its outcome is not reported again: the hub's
    own `Retry-After` of a refusal that holds (`429`, `5xx`)."""
    unavailable: bool = False
    """The hub answered without the route once (logged once per daemon)."""


def memory(context: Any) -> Memory:
    found = getattr(context, ATTRIBUTE, None)
    if not isinstance(found, Memory):
        found = Memory()
        setattr(context, ATTRIBUTE, found)
    return found


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.notices {text}\n")
    context.log.flush()


def _ids(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(item, str) and _UUID_RE.fullmatch(item) for item in value):
        return None
    return tuple(value)


def _turn_valid(value: Mapping[str, Any], kind: object) -> bool:
    """A notice's `turn` in the contract's form (#2310): absent, or on a notice of the kind `early_stop` an integer of
    1 to `TURN_MAX` (a bool is none). Absence and null differ (#2335, Review 2 of #2310 finding 9): a `turn` that is
    null, or that stands on a notice of another kind, is malformed."""
    if "turn" not in value:
        return True
    turn = value["turn"]
    return kind == "early_stop" and type(turn) is int and 1 <= turn <= TURN_MAX


def notice_of(value: object) -> Notice | None:
    """A notice as the hub sends it (package docstring, "Fetch"), None when any field is missing or malformed."""
    if not isinstance(value, Mapping):
        return None
    ident, kind, session, prompt = (value.get(key) for key in ("id", "kind", "session_id", "prompt_id"))
    if not all(isinstance(item, str) and _UUID_RE.fullmatch(item) for item in (ident, session, prompt)):
        return None
    text, line, covers = value.get("text"), value.get("line"), _ids(value.get("covers"))
    if kind not in CAUSES or covers is None:
        return None
    if not isinstance(text, str) or not text.strip() or len(text) > TEXT_MAX:
        return None
    if not isinstance(line, str) or not line.strip() or "\n" in line or not _turn_valid(value, kind):
        return None
    turn = value.get("turn")
    return Notice(str(ident), str(kind), str(session), str(prompt), text, line, covers, turn)


async def fetch(context: Any) -> list[Notice] | None:
    """The hub's open notices for the sessions of this device; None while the hub cannot be asked or has no such route
    (logged once per daemon); malformed notices are logged and left out."""
    sync = runtime(context)
    if sync is None:
        return None
    try:
        answer = await sync.client.request("GET", TARGET)
    except HubRefusal as refused:
        kept = memory(context)
        if not kept.unavailable:
            kept.unavailable = True
            _line(context, f"fetch_refused code={refused.code}")
        return None
    except HubTransportError as failed:
        _line(context, f"fetch_failed error={type(failed).__name__}")
        return None
    listed = answer.get("notices") if isinstance(answer, dict) else None
    found: list[Notice] = []
    for value in listed if isinstance(listed, list) else []:
        notice = notice_of(value)
        if notice is None:
            ident = value.get("id") if isinstance(value, Mapping) else None
            _line(context, f"notice_invalid id={ident if isinstance(ident, str) and _UUID_RE.fullmatch(ident) else ''}")
            continue
        found.append(notice)
    return found


async def rests(context: Any, session_id: str) -> bool:
    """The session still rests at the end of its turn (`TURN_BOUND`): its record is `idle` or `suspended` and no
    instruction of a person waits for it; False without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None or await instruction_waits(deliverer, session_id):
        return False
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
    return session is not None and session.state in RESTING


async def at_turn(context: Any, session_id: str, turn: int) -> bool:
    """The session is `idle` at the turn `turn` (`IDLE_ONLY`, #2310): its record is `idle`, the newest turn its guest
    began is that one (`records.turn_of`: every `prompt_accepted` counts one more, an instruction of a person, text
    typed into its pane and a prompt of the platform alike), and no instruction of a person waits for it, also none
    handed to the guest and not accepted yet (`instruction_waits` with `handed`). False without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None or await instruction_waits(deliverer, session_id, handed=True):
        return False
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, session_id)
        newest = await records.turn_of(conn, session_id)
    return session is not None and session.state == "idle" and newest == turn


async def hand(context: Any, notice: Notice) -> str:
    """Hand the notice to its session (package docstring, "Hand-over"): `delivered`, or `held` while the session cannot
    take it now (the hub lists only sessions this device runs), for a kind of `TURN_BOUND` while the session no longer
    rests at its turn's end (`rests`), and for a kind of `IDLE_ONLY` unless the session is idle at the very turn the
    notice answers (`Notice.turn`) before and again under its lock (`at_turn`, `drivers.deliver` with `still`); such a
    notice without a turn (a case an older runner reported) is `held`: nothing tells which turn it answers.

    A guest of `guest_features.CONTINUATION_TURN` gets the turn with the registration (#2335, Review 2 of #2310 finding
    1): it takes the registration only while its count of accepted prompts is that turn and accepts the prompt only
    while it still is, else withdraws it; the hand-over is then `REGISTERED` and its outcome `settled` by the
    acceptance. An older guest's registration is the outcome, as before: a newer turn the guest accepts between
    `still()` and the registration lets the continuation run after that turn (the limit of an older guest).
    A session an older runner started on a guest of the change holds no count, so the guest refuses every continuation
    with its turn (`state_conflict`) and the runner reports it `held` until the session's next start: never a wrong
    continuation, only a missed one (the limit of a session started before the runner's upgrade)."""
    bound: dict[str, Any] = {}  # `still` only for `IDLE_ONLY`: the other kinds' hand-over is as before
    carried: list[bool] = []
    if notice.kind in IDLE_ONLY:
        if notice.turn is None:
            return HELD
        answered: int = notice.turn
        if not await at_turn(context, notice.session_id, answered):
            return HELD

        async def still() -> bool:
            return await at_turn(context, notice.session_id, answered)

        bound.update(still=still, turn=answered, turned=lambda: carried.append(True))
    elif notice.kind in TURN_BOUND and not await rests(context, notice.session_id):
        return HELD
    line = speaker.check(speaker.PLATFORM + notice.line)
    handed = await drivers.deliver(
        context, notice.session_id, notice.prompt_id, notice.text, line=line, cause=CAUSES[notice.kind], **bound
    )
    if not handed:
        return HELD
    return REGISTERED if carried else DELIVERED


_DECIDED = (
    "SELECT accepted_at IS NOT NULL, refused_at IS NOT NULL FROM runner.platform_prompt"
    " WHERE prompt_id = %s AND session_id = %s"
)
"""Whether the guest accepted the continuation's platform prompt, and whether it refused it (`refused_at`)."""


async def settled(context: Any, notice: Notice) -> str | None:
    """The outcome of a continuation registered with its turn (`REGISTERED`): `delivered` once the guest accepted it
    (`credentials.acting.prompt_accepted` marks its platform prompt); `held` once the guest refused it for any reason
    (`credentials.acting.prompt_refused`: `delivery_failed`, or `unregistered` when it withdrew it; Review 1 of #2335,
    finding 4), or once a newer turn began without it - the guest accepts it only at its turn, so it withdrew it or
    will (`agent_guest.prompts`); None while none of these. The acceptance and the turn count are written with the same
    `prompt_accepted` record, so one read tells them apart. None without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None or notice.turn is None:
        return None
    async with deliverer.env.transaction() as conn:
        cur = await conn.execute(_DECIDED, (notice.prompt_id, notice.session_id))
        row = await cur.fetchone()
        newest = await records.turn_of(conn, notice.session_id)
    if row is not None and row[0]:
        return DELIVERED
    if row is not None and row[1]:
        return HELD
    return HELD if newest != notice.turn else None


def _now() -> float:
    return asyncio.get_running_loop().time()


async def report(context: Any, notice: Notice, outcome: str) -> None:
    """`POST /v1/device/notices/{id}` once per outcome (package docstring, "Outcome"). The outcome counts as told only
    when the hub took it (`2xx`) or answered that the notice is no longer open (`404 not_found`); any other refusal, and
    a hub that cannot be reached, is told again with a later fetch - after a refusal that names `Retry-After` (`429`,
    `5xx`) not before the hub's time has passed."""
    sync = runtime(context)
    kept = memory(context)
    key = notice.key
    if sync is None or kept.reported.get(key) == outcome or _now() < kept.not_before.get(key, 0.0):
        return
    body = {"kind": notice.kind, "outcome": outcome, "session_id": notice.session_id, "covers": list(notice.covers)}
    try:
        await sync.client.request("POST", f"{TARGET}/{notice.id}", body)
    except HubRefusal as refused:
        _line(context, f"report_refused id={notice.id} code={refused.code}")
        if refused.status != 404:
            if refused.retry_after is not None:
                kept.not_before[key] = _now() + refused.retry_after
            return
    except HubTransportError as failed:
        _line(context, f"report_failed id={notice.id} error={type(failed).__name__}")
        return
    kept.reported[key] = outcome
    kept.delivered.discard(key)
    kept.unreported.pop(key, None)
    kept.tries.pop(key, None)
    kept.not_before.pop(key, None)


async def run_once(context: Any) -> int:
    """One fetch: every notice handed and its outcome reported; the number of notices the hub listed. A notice handed
    whose `delivered` the hub has not taken yet is only reported again, never handed again; one of `REPORT_UNLISTED`
    also after the hub no longer lists it (`Memory.unreported`). A failure of one notice is logged and ends only that
    notice's round."""
    notices = await fetch(context)
    if notices is None:
        return 0
    kept = memory(context)
    listed = {notice.key for notice in notices}
    keep = listed | set(kept.unreported) | set(kept.registered)
    for gone in [key for key in kept.reported if key not in listed]:
        del kept.reported[gone]
    kept.delivered &= keep
    for gone in [key for key in kept.not_before if key not in keep]:
        del kept.not_before[gone]
    for notice in notices:
        try:
            if notice.key in kept.delivered:
                outcome: str | None = DELIVERED
            elif notice.key in kept.registered:
                outcome = await _settle(context, kept, notice)
            else:
                outcome = await hand(context, notice)
                if outcome == REGISTERED:
                    kept.registered[notice.key] = notice
                    outcome = None
                else:
                    _delivered(kept, notice, outcome)
            if outcome is not None:
                await report(context, notice, outcome)
        except Exception as exc:  # this notice only: the next fetch carries it again
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")
    await _settle_unlisted(context, kept, listed)
    await _report_unlisted(context, kept, listed)
    return len(notices)


def _delivered(kept: Memory, notice: Notice, outcome: str) -> None:
    if outcome == DELIVERED:
        kept.delivered.add(notice.key)
        if notice.kind in REPORT_UNLISTED:
            kept.unreported[notice.key] = notice


async def _settle(context: Any, kept: Memory, notice: Notice) -> str | None:
    """The outcome of a registered continuation once `settled`; it then leaves `Memory.registered`."""
    outcome = await settled(context, notice)
    if outcome is not None:
        del kept.registered[notice.key]
        kept.tries.pop(notice.key, None)
        _delivered(kept, notice, outcome)
    return outcome


async def _settle_unlisted(context: Any, kept: Memory, listed: set[Key]) -> None:
    """Every registered continuation the hub no longer lists (the session took it and works, or a newer turn began):
    settled and reported, at most `UNREPORTED_TRIES` fetches after its listing ended, then given up
    (`settle_given_up`). A failure of one ends only its round."""
    for key, notice in list(kept.registered.items()):
        if key in listed:
            continue
        kept.tries[key] = kept.tries.get(key, 0) + 1
        if kept.tries[key] > UNREPORTED_TRIES:
            del kept.registered[key], kept.tries[key]
            _line(context, f"settle_given_up id={notice.id}")
            continue
        try:
            outcome = await _settle(context, kept, notice)
            if outcome is not None and key not in kept.unreported:
                await report(context, notice, outcome)
        except Exception as exc:
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")


async def _report_unlisted(context: Any, kept: Memory, listed: set[Key]) -> None:
    """The `delivered` of every handed notice of `REPORT_UNLISTED` the hub no longer lists and has not taken, at most
    `UNREPORTED_TRIES` fetches after its listing ended. A failure of one ends only its report."""
    for key, notice in list(kept.unreported.items()):
        if key in listed:
            continue
        kept.tries[key] = kept.tries.get(key, 0) + 1
        if kept.tries[key] > UNREPORTED_TRIES:
            # the hub keeps refusing it: given up, so the memory stays bounded (`UNREPORTED_TRIES`)
            del kept.unreported[key], kept.tries[key]
            kept.delivered.discard(key)
            kept.not_before.pop(key, None)
            _line(context, f"report_given_up id={notice.id}")
            continue
        try:  # no longer listed (the session took the prompt and works): the delivery still reaches the hub
            await report(context, notice, DELIVERED)
        except Exception as exc:
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")


def _wake(context: Any) -> asyncio.Event:
    found = getattr(context, WAKE_ATTRIBUTE, None)
    if not isinstance(found, asyncio.Event):
        found = asyncio.Event()
        setattr(context, WAKE_ATTRIBUTE, found)
    return found


async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `notice_now {}`: the notices are fetched at once (`run`). It carries nothing and is never trusted."""
    _wake(context).set()


async def run(context: Any) -> None:
    """The daemon task `notices`: a fetch with every hint `notice_now`, and for a lost hint with the conflict watch's
    tick (`events.TICK_S`). A failing fetch is logged and the loop goes on."""
    wake = _wake(context)
    while not context.stopping.is_set():
        await events.until(context, wake, events.TICK_S)
        wake.clear()
        try:
            await run_once(context)
        except Exception as exc:
            _line(context, f"tick_failed error={type(exc).__name__}")
