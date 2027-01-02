"""Fetch, hand-over and outcome of the hub's notices (package docstring)."""

from __future__ import annotations

import asyncio
import functools
import math
import re
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from psycopg.types.json import Jsonb

from agent_runner.credentials.acting import RETRIES, Retry, sent_with
from agent_runner.crypto.ids import uuid7, uuid7_ms
from agent_runner.github import events
from agent_runner.modes import drivers
from agent_runner.prompts import speaker
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.prompts.wake import instruction_waits
from agent_runner.sessions import records
from agent_runner.subagents.guest_features import JOBS_ATTEMPT, current_guest
from agent_runner.sync.hints import at_once
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/notices"
ATTRIBUTE = "hub_notices"
WAKE_ATTRIBUTE = "hub_notices_wake"
CHANNEL = "runner_notices"
"""The database channel that wakes the fetch (`session_state` sends, `tasks.listen` hears)."""
CAUSES = {
    "monitor": "monitor",
    "coordinator": "mode",
    "pull": "mode",
    "supervision": "branch",
    "moved_target": "branch",
    "early_stop": "branch",
    "note": "branch",
}
"""The kinds this device hands, each with the cause of its stored platform prompt (a job of the working mode
`coordinator` is a mode's prompt, as a driver's wake; so is a notice of the guard of open pull requests, ADR-1517; a
wake of the hub's supervision of a task's pull requests is a notice about its branches, as the conflict watch's,
ADR-1490; so are the notes of other tasks about its pull requests, ADR-2925; so is the hub's answer of the moved-target
check, ADR-1316 P9b, as the runner's own answer was before, and the hub's continuation of an early stop, #2194, which
continues the same instruction as that answer does)."""
SHARED = frozenset({"pull", "supervision", "note"})
"""The kinds whose notices may share a turn with the other notices that wait for the session (ADR-5761,
`speaker.register`): the hub learns of each that it was accepted, and nothing reads the turn it began. A job of the
coordinator is judged by its own turn, the kinds of `TURN_BOUND` answer one turn's end, and what a monitor found is the
one thing its turn is about: each keeps a turn of its own."""
REPORT_UNLISTED = frozenset({"coordinator", "moved_target", "early_stop", "note", "pull"})
"""The kinds whose `delivered` is reported until the hub took it, also once the hub no longer lists the notice: the
hub lists a moved-target answer only while its session has ended its turn, so after the session took the prompt a
lost report (a `503` of the hub's audit lock, a transport error) would never reach the hub: the session's audit would
lack the delivery, and the hub's bound of two answers in a row would hold a next case for `DELIVERY_HOLD_MAX` before it
counts the answer anyway (ADR-497, `agent_hub.movedtarget.store.answers_in_row`). The hub's continuation of an early
stop (#2194) is listed the same way, so its delivery reaches the session's audit as well. So are the notes of other
tasks (ADR-2925): with a further note the hub lists another notice that covers the reported ones too (`_overlaps`),
as it does once the oldest job of a coordinator's prompt is gone or a further one came.
So are the jobs of the coordinator (ADR-1417 section 5): the hub does not list every job while its session's turn runs,
and a pull request gets no further job before its last one is delivered.
So is a notice of an open pull request (ADR-1517 section 10): the guard takes an order back once its step was done, and
a hub that never learns of the delivery counts no wake and orders the next one too early. Every other kind is forgotten
with its listing, as before; one the hub lists again is reported `delivered` from the runner's store (`taken`)."""
STORED = frozenset({"pull"})
"""The kinds of `REPORT_UNLISTED` whose open report is kept in the runner's store (`notice_unreported`, `unreported`),
so a restart of the daemon does not lose it (#5303). The hub lists a job of the coordinator again instead."""
JOBS = frozenset({"coordinator"})
"""The kinds whose `covers` are jobs of their own: another prompt may hold one of them (`taken`, `pending`). Those of a
notice of an open pull request are the order and the marks of the rows its text names, which its next order may share:
they say nothing of another prompt."""
COVERS_KEPT = JOBS | STORED
"""The kinds whose hand-over keeps the notice's `covers` with its platform prompt (`notice_covers`, `_keeping`): one
prompt holds several jobs, and a second hand-over of one starts a second review or fix (#4699); and the report of a
notice of an open pull request names exactly the rows the session got, whatever the hub lists by then."""
HOLDS = frozenset({"id_conflict", "state_conflict"})
"""The guest's refusals of a registration after which it may hold the prompt of an earlier one: another text of it, or
this one, which it accepted (`_keeping`)."""
PENDING_S = 900.0
"""How long a notice waits, by the rest of its session added up over its turns, for a registered prompt that holds one
of its jobs and that the guest neither accepted nor refused (`pending`): the bound of the hub for a job not confirmed
(`agent_hub.supervision.rules.DELIVERY_BOUND`). A resting session gets a prompt its guest holds within seconds, so after
that time the guest has lost it, as at a suspension or a move to another VM, and the job is handed again."""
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
"""How many fetches a handed notice of `REPORT_UNLISTED` that is bound to nothing in the runner's store is reported
again after the hub no longer lists it under its ID, while the hub keeps refusing it with another answer than `404` (a
fetch before the hub's `Retry-After` passed sends nothing and does not count): about an hour at the tick of
`events.TICK_S`; then it is given up (`report_given_up`), so `Memory.unreported` stays bounded (the hub
counts the answer as delivered after its own hold, `agent_hub.movedtarget.store.DELIVERY_HOLD_MAX`), as on develop. A
continuation bound to its notice (`REGISTERED`) is never given up by a count (`_settle_unlisted`), nor is a report kept
in the store (`STORED`, `_report_stored`) once the guest accepted its prompt."""
DELIVERED, HELD = "delivered", "held"
REGISTERED = "registered"
"""Not an outcome the hub learns: the continuation of an early stop went to a guest of
`guest_features.CONTINUATION_TURN` with its turn (#2335, Review 2 of #2310 finding 1), and only the guest's acceptance
decides it (`settled`); until then nothing is reported. Such a continuation is bound to its notice in the runner's
store (`bound`), so its outcome reaches the hub also after a lost answer of the guest and after a restart of the
daemon (#2335, Review 2 of #2335 finding 4). The binding is kept until the hub took the outcome or answered `404`, or
the guest refused the registration, or the task's wipe removes its row: no count of the device gives up an outcome the
hub has not taken (rule E-76; Review 2 of #2335 at 80407f6, finding 8)."""
BOUND_LIMIT = 100
"""The page of bound continuations one fetch reads besides the bindings of the notices the hub lists (`bound`): the
next page after the one the fetch before read, in the order of their platform prompts, from the oldest again once a
page is not full. So every bound continuation is read again within one fetch more than there are full pages (the last
page that is not full, or the empty one when their number is a multiple of `BOUND_LIMIT`), however many are bound - a
session may hold more than one while the hub refuses to take an outcome (`429`, `5xx`) - and a listed one is read with
every fetch whatever page it is on."""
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
class Wait:
    """The rest of a session since a notice waits for one of its prompts (`pending`), added up over its turns."""

    session_id: str
    rested: float = 0.0
    since: float | None = None
    """The time of the daemon's loop since which the session rests; None while it works."""
    newest: float = -math.inf
    """The time of the newest state seen. Each is read under the lock of the session's row, and the journal tells its
    own only after its commit: one that comes late is older than what a fetch read meanwhile."""
    holds: bool = False
    """The newest fetch left a notice because this wait had not ended yet (`pending`); `_pause` then looks again at its
    end, also when that passed during the same fetch."""

    def seen(self, resting: bool, now: float) -> float:
        """The session rests or works at `now`: the seconds it rested so far. A state older than `newest` changes
        nothing."""
        if now < self.newest:
            return self.rested
        self.newest = now
        if self.since is not None:
            self.rested += now - self.since
        self.since = now if resting else None
        return self.rested

    def left(self, now: float) -> float:
        """The seconds until the wait ends if the session goes on resting; without an end while it works."""
        return math.inf if self.since is None else PENDING_S - self.rested - (now - self.since)


@dataclass(frozen=True)
class Answer:
    """What the guest's answer to the registration of a prompt with jobs tells (`_keeping`)."""

    covers: list[str]
    """The jobs the prompt at the guest holds."""
    earlier: tuple[str | None, bool] | None = None
    """Only when the guest did not take the registration: the attempt to bind now, and whether the guest's refusal of
    the registration before was stored and still counts after this answer. The attempt is that of the registration
    before or, where none was bound and the guest may hold the prompt, this one's own (`HOLDS`). None after `2xx`."""
    attempts: list[dict[str, Any]] = field(default_factory=list)
    """Only when the guest did not take the registration: what each registration before it named (`notice_attempts`),
    without this one, which the guest can no longer accept."""


@dataclass
class Memory:
    """What the fetches of this daemon keep between rounds, only for the notices the hub lists."""

    reported: dict[Key, str] = field(default_factory=dict)
    """Notice and session -> the outcome the hub took: the same outcome is not reported twice for the same session; a
    notice the hub lists for another session is handed and reported anew."""
    delivered: dict[Key, Notice] = field(default_factory=dict)
    """The notices handed whose `delivered` the hub has not taken yet, each as it was handed: reported again so, not
    handed again."""
    unreported: dict[Key, Notice] = field(default_factory=dict)
    """The handed notices of `REPORT_UNLISTED` whose `delivered` the hub has not taken yet, kept also after the hub no
    longer lists them, and reported with every fetch until the hub takes it or answers `404` (`report`), at most
    `UNREPORTED_TRIES` fetches after the listing ended (`tries`)."""
    tries: dict[Key, int] = field(default_factory=dict)
    """Notice and session -> the fetches that sent its `delivered` again after the hub no longer listed it under this
    ID (only a notice of `unreported`, never a bound continuation); a fetch before the hub's time (`not_before`) sends
    nothing and does not count."""
    bound_after: tuple[Any, str] | None = None
    """Where the next page of bound continuations starts: the creation time and the prompt ID of the last one of a full
    page, None to start from the oldest (`bound`)."""
    unreported_after: tuple[Any, str] | None = None
    """Where the next page of the open reports of the runner's store starts, as `bound_after` (`unreported`)."""
    not_before: dict[Key, float] = field(default_factory=dict)
    """Notice and session -> the time of the daemon's loop before which its outcome is not reported again: the hub's
    own `Retry-After` of a refusal that holds (`429`, `5xx`). Kept until the hub took the outcome or that time passed,
    also while a bound continuation is on no page `bound` read (`run_once`), so each entry lives at most its
    `Retry-After`. For a bound continuation the time is also kept in the runner's store (`notice_not_before`, `_WAIT`),
    and a daemon after a restart takes it from there when `bound` reads it (Review 2 of #2335 at 80407f6, finding 7)."""
    waits: dict[str, Wait] = field(default_factory=dict)
    """The ID of a prompt a listed notice waited for -> how long its session rested since (`pending`); it ends once the
    guest accepted or refused the prompt or the session ended (`observed`)."""
    unstored: dict[tuple[str, str], Answer] = field(default_factory=dict)
    """The ID of a prompt and its session -> what the guest's answer to its registration tells, until that is stored:
    when storing it fails, it is stored before anything else is handed (`_store_answers`)."""
    tried: set[Key] = field(default_factory=set)
    """What this fetch reported already, whatever became of it: each report goes at most once per fetch."""
    told: list[Notice] = field(default_factory=list)
    """The notices whose `delivered` the hub took, or answered with `404`, in this fetch (`_follow`)."""
    followed: set[Key] = field(default_factory=set)
    """The reports after which the notices were fetched again at once for the jobs they left (`_follow`), kept while
    the hub still lists their item: one fetch each, so a hub that goes on listing it never makes the loop spin."""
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
    acceptance. The registration also carries a new identity of this attempt (`attempt`), bound with it and named by
    the guest in its refusal (`credentials.acting.prompt_refused`). Before the registration is sent the notice is bound
    to the continuation's platform prompt (`_BIND`), so
    an answer of the guest that is lost counts as `REGISTERED` too, and the binding survives a restart of the daemon
    (`bound`); a refusal of the guest removes it again (`unbind`) and is `held`. A `2xx` answer of the guest is kept
    with the binding with the VM that gave it (`_REGISTERED`, `notice_registered_vm`), which decides how `again`
    registers it once more. An older guest's registration is the outcome, as before: a newer turn the guest accepts
    between `still()` and the registration lets the continuation run after that turn (the limit of an older guest).
    A session an older runner started on a guest of the change holds no count, so the guest refuses every continuation
    with its turn (`state_conflict`) and the runner reports it `held` until the session's next start: never a wrong
    continuation, only a missed one (the limit of a session started before the runner's upgrade).

    A kind of `COVERS_KEPT` keeps what its prompt holds, and the attempt of its registration, before that is sent, and
    corrects it by the guest's answer (`_keeping`, `taken`)."""
    extra: dict[str, Any] = {}  # `still` only for `IDLE_ONLY`: the other kinds' hand-over is as before
    carried: list[bool] = []
    if notice.kind in IDLE_ONLY:
        if notice.turn is None:
            return HELD
        answered: int = notice.turn
        if not await at_turn(context, notice.session_id, answered):
            return HELD
        attempt = _attempt()  # this registration's identity, bound before it is sent (`_BIND`, `again`)

        async def still() -> bool:
            return await at_turn(context, notice.session_id, answered)

        async def bind(conn: Any, _vm_id: str) -> bool:
            covers = list(notice.covers)
            await conn.execute(_BIND, (notice.id, covers, answered, attempt, notice.prompt_id, notice.session_id))
            carried.append(True)
            return True

        async def registered(conn: Any, vm_id: str) -> None:
            await conn.execute(_REGISTERED, (vm_id, notice.prompt_id, notice.id))

        extra.update(still=still, turn=answered, attempt=attempt, bind=bind, registered=registered)
    elif notice.kind in TURN_BOUND and not await rests(context, notice.session_id):
        return HELD
    elif notice.kind in COVERS_KEPT:
        extra.update(_keeping(context, notice))
    if notice.kind in SHARED:
        extra["shared"] = True
    line = speaker.check(speaker.PLATFORM + notice.line)
    try:
        handed = await drivers.deliver(
            context, notice.session_id, notice.prompt_id, notice.text, line=line, cause=CAUSES[notice.kind], **extra
        )
    finally:
        unstored = memory(context).unstored.get((notice.prompt_id, notice.session_id))
        if unstored is None or unstored.earlier is None:  # else a refusal still counts with it (`_store_answers`)
            RETRIES.pop(notice.prompt_id, None)  # the registration is over, with or without an answer (`_keeping`)
    if not handed:
        if carried:
            await unbind(context, notice)
        return HELD
    return REGISTERED if carried else DELIVERED


def _keeping(context: Any, notice: Notice) -> dict[str, Any]:
    """What `drivers.deliver` calls so the runner keeps which jobs the prompt at the guest holds (`COVERS_KEPT`). The
    guest never replaces the text of a prompt ID (`agent_guest.prompts.PromptRegistry.register`), so its answer tells
    which text it holds:

    - `2xx`: the one of this registration, so exactly the notice's jobs.
    - `state_conflict`: it accepted that same text before, or its session is not active: nothing new is known.
    - Any other refusal, as `id_conflict` for another text than the one it holds: nothing of this registration, so
      what was kept before stays.

    Until the answer is stored the daemon keeps it itself (`Memory.unstored`), also when no transaction could be opened
    for it: the row names only the jobs of both lists meanwhile, and one it lacks would be handed under another ID too.

    Until the answer, and when it is lost, the guest may hold an earlier text or this one: only the jobs both name are
    kept (`sending`), so a job the session may not have got is handed again, never lost. A job only one of them names
    can then be done twice (ADR-3486, consequences). What each registration named is kept beside it with its attempt
    (`notice_attempts`, `acting.sent_with`): the acceptance names the one the guest took, and from then on the prompt
    holds that one's jobs, also after a restart (`acting.prompt_accepted`, #5547). A registration the guest refused
    leaves that list again, whatever the code: the guest took nothing of it, so its attempt is never accepted, and any
    number of refused retries makes the runner forget nothing. A guest that names no attempt leaves the shorter list.

    A new prompt is stored with an empty list (`acting.continuation`, `holds_jobs`): nothing of it was sent, so the
    first registration's jobs are kept whole. A list counts as empty too once the refusal of the attempt bound with it
    was read, since the guest holds nothing of it. A refusal read while none was bound proves less: an older runner may
    have registered the prompt several times without one, and the guest may hold a later registration than the one it
    refused, so only the jobs both lists name are kept. When the guest refuses the registration after an empty list,
    whatever its code, it still holds nothing, so no job waits. A prompt stored without a list is an older runner's,
    which may have registered it with a list nobody knows: only the job that names the prompt was surely in it.

    While none was bound, `id_conflict` tells that the guest holds a registration of the prompt, and `state_conflict`
    that it may have accepted one whose acceptance is unread (`HOLDS`). Nothing tells which registration a refusal
    without an attempt was of, so none counts then, whether it was read before this registration, while it was under way
    or is read later: the attempt of this registration stays bound, which no refusal names, as the guest took nothing of
    it. The jobs wait for the acceptance or for `PENDING_S` of rest, also where the refusal was of the text held.

    The runner may read the refusal of an earlier registration only after this one, and that refusal must not release
    the jobs. So each registration gets an identity (`_attempt`), bound before it is sent and named by a guest of
    `guest_features.JOBS_ATTEMPT` in its refusal; only that one marks the prompt refused
    (`credentials.acting.prompt_refused`, #4786). An older guest names none: the first registration, also the first
    after a refusal that was read, binds none, so its refusal counts, and a later one binds one that no refusal names,
    so its jobs wait for the acceptance or for `PENDING_S` of rest. A registration the guest refused itself leaves an
    identity bound before it: the guest took nothing of it. The refusal of that earlier one may arrive while the guest
    answers this registration, when another identity is bound: it is kept until then (`credentials.acting.RETRIES`) and
    bound again with it, so its jobs are handed at once (#5236).

    Once the registration is about to go, a wait for the prompt starts anew (`Memory.waits`), whatever becomes of the
    answer: the guest may have got the prompt again just now, and the end of the old wait would hand its jobs twice.

    Of a notice of an open pull request the same is kept: the order and the marks of the rows its text names take the
    place of the jobs, so a mark the session may not have got is not reported. With them goes the open report
    (`notice_unreported`, `STORED`), which counts once the guest accepted the prompt (`unreported`)."""
    covers = list(notice.covers)
    unreported_id = notice.id if notice.kind in STORED else None
    # the jobs kept before, those kept until the answer, the attempt bound before, whether the guest refused it, the
    # attempt of this registration, and what each one before it named
    earlier: list[tuple[list[str], list[str], str | None, bool, str, list[dict[str, Any]]]] = []

    async def sending(conn: Any, vm_id: str) -> str | None:
        row = await (await conn.execute(_KEPT, (notice.prompt_id, notice.session_id))).fetchone()
        if row is None:
            return None  # accepted already: what it holds is known
        listed, bound, refused, known = row
        before = [notice.id] if listed is None else list(listed)
        # a refusal that named no attempt may be of an earlier registration than the one the guest holds
        emptied = not before or (refused and bound is not None)
        both = covers if emptied else [item for item in before if item in covers]
        # later than every attempt sent before: one the guest did not take is bound no longer, but still known
        before_it = [one for one in (bound, known[-1]["last"] if known else None) if one is not None]
        attempt = _attempt(max(before_it, default=None))
        earlier.append((before, both, bound, refused, attempt, list(known or ())))
        # before the commit: a refusal read from now on waits for this row
        RETRIES[notice.prompt_id] = Retry(notice.session_id, bound)
        named = await current_guest(conn, vm_id, JOBS_ATTEMPT)
        # as a first registration: nothing was sent, or the guest refused the list the runner knows
        first = bound is None and (not before or (listed is not None and refused))
        sends = None if first and not named else attempt
        named_so_far = Jsonb(sent_with(known, attempt if named else None, covers))
        await conn.execute(_SEND, (both, sends, unreported_id, named_so_far, notice.prompt_id, notice.session_id))
        return attempt if named else None

    def sent() -> None:
        memory(context).waits.pop(notice.prompt_id, None)

    async def answered(refusal: str | None) -> None:
        if not earlier:
            return
        before, both, bound, refused, attempt, known = earlier[0]
        if refusal is None:
            answer = Answer(covers)
        else:
            # the guest may hold an earlier registration, and a refusal that named no attempt may be of another one
            unproven = bound is None and bool(before) and refusal in HOLDS
            stays = (attempt, False) if unproven else (bound, refused)
            answer = Answer(both if before and refusal == "state_conflict" else before, stays, known)
        # before any transaction is opened: that can fail as well, and the guest tells this only once
        memory(context).unstored[notice.prompt_id, notice.session_id] = answer
        await _store_answers(context)

    return {"sending": sending, "sent": sent, "answered": answered}


_last_attempt_ms: list[int] = [0]
"""The time of the newest attempt this process made (`_attempt`): a position of this process only."""


def _attempt(bound: str | None = None) -> str:
    """A new identity of a registration's attempt (`hand`, `again`): a UUIDv7 whose time is later than that of every
    attempt this process made and than that of the attempt bound with the continuation (`bound`), so the attempts of
    one continuation ascend in the order the guest compares (`agent_guest.prompts._older`; Review 2 of #2335 at
    217e299, point 2). A UUIDv7 alone is no such order: random bits order two of one millisecond, and the wall clock
    may go back, also across a restart of the daemon."""
    floor = _last_attempt_ms[0] if bound is None else max(_last_attempt_ms[0], uuid7_ms(bound))
    ms = max(time.time_ns() // 1_000_000, floor + 1)
    _last_attempt_ms[0] = ms
    return uuid7(unix_ms=ms)


async def again(context: Any, notice: Notice) -> None:
    """Register a bound continuation that is not settled yet once more while its session is still idle at its turn
    (`run_once`, #2335, Review 2 of #2335 finding 3): a restart of the guest's control process loses its queued
    deliveries but not its registration, and the guest takes the same prompt with the same turn again and queues it
    (`agent_guest.prompts.PromptRegistry.register`). Its answer decides nothing: the acceptance does (`settled`).
    It is no new hand-over: the platform prompt keeps a refusal the journal wrote meanwhile (`acting.continuation`), and
    in the transaction that checked the guest, before the registration is sent, the binding must still be the notice's
    and neither accepted nor refused (`_UNDECIDED`), else nothing is sent (Review 2 of #2335 at 80407f6, finding 6).
    A confirmed registration is marked `again`, and only a guest of `guest_features.CONTINUATION_AGAIN` gets it:
    that guest creates nothing for it and takes it only while the unused row of exactly that prompt still holds its
    turn, so a refusal, a withdrawal or the acceptance the runner has not read yet is answered `state_conflict` and
    never brings the continuation back. To any other guest nothing is sent; the binding is left for the acceptance or a
    newer turn (Review 1 of #2335 at 820195a, findings 2 and 3).

    Only a registration the guest of the session's current VM confirmed (`2xx`, `notice_registered_vm`) is
    registered again marked `again`. While no guest confirmed it - the daemon stopped after the binding was stored
    and before the request went out, the guest was not reached, or its answer was lost - or a guest of another VM
    did before the session moved (a resume on another VM, `prompts.resume`, whose guest holds no row of it), it is
    registered once more as at the hand-over, with its turn and without the mark (`retry`), so a guest that never
    had it creates it at its turn (Review 2 of #2335 at 4872965, finding 2; Review 1 of #2335 at 50aa2f6, finding
    1). A guest that took it and still holds its unused row takes the same prompt and text again and creates
    nothing; one that accepted it, or withdrew it because a newer turn was accepted, refuses it at its turn
    (`state_conflict`). In the transaction that checked the guest the binding must still be undecided and confirmed
    by the guest it goes to or not, as read before (`_UNDECIDED` with that VM). Such a retry creates the row anew
    in two cases only: a refusal of the guest at the same turn (`delivery_failed`) the runner has not read yet - a
    new hand-over after such a refusal creates it as well, and the guest still accepts it only at its turn -, and
    when it goes to the guest of another VM than the one whose guest took it, whether the runner stored that
    guest's answer or not. Each retry therefore carries a new identity of its attempt, later than the bound one
    (`_attempt`), bound in that transaction before it is sent (`_UNDECIDED`); a registration marked `again` carries
    the bound one, as it creates nothing. The guest refuses an attempt older than the newest it took. The
    guest keeps the identity of the newest registration it took with its row and names it in its refusal, and only a
    refusal that names the bound identity settles the continuation `held` (`credentials.acting.prompt_refused`): the
    refusal of an earlier attempt the runner reads after the retry no longer settles one the guest created anew, and
    the outcome is that row's acceptance, refusal or a newer turn (Review 2 of #2335 at 25f020d, finding 3). After a
    lost VM, a continuation the old guest accepted but whose acceptance the runner had not read is created again on
    the new VM and can run a second time, as an instruction is handed again there; what that first run did outside
    the VM can then happen twice (no at-most-once guarantee, a limit the owner accepted on 2026-12-24, ADR-2194)."""
    if notice.turn is None:
        return
    answered: int = notice.turn
    deliverer = deliverer_for(context)
    if deliverer is None or not await at_turn(context, notice.session_id, answered):
        return
    async with deliverer.env.transaction() as conn:
        row = await (await conn.execute(_CONFIRMED, (notice.prompt_id, notice.id))).fetchone()
    if row is None:
        return  # unbound meanwhile: nothing to register again
    confirmed = bool(row[0])
    bound = None if row[1] is None else str(row[1])
    # marked `again` the guest creates nothing, so the bound identity stays; a retry may create the row: a newer one
    attempt = bound if confirmed else _attempt(bound)

    async def still() -> bool:
        return await at_turn(context, notice.session_id, answered)

    async def undecided(conn: Any, vm_id: str) -> bool:
        found = await conn.execute(_UNDECIDED, (attempt, notice.prompt_id, notice.id, vm_id, confirmed))
        return await found.fetchone() is not None

    async def registered(conn: Any, vm_id: str) -> None:
        await conn.execute(_REGISTERED, (vm_id, notice.prompt_id, notice.id))

    line = speaker.check(speaker.PLATFORM + notice.line)
    await drivers.deliver(
        context,
        notice.session_id,
        notice.prompt_id,
        notice.text,
        line=line,
        cause=CAUSES[notice.kind],
        still=still,
        turn=answered,
        attempt=attempt,
        bind=undecided,
        again=confirmed,
        retry=True,
        registered=registered,
    )


_BIND = (
    "UPDATE runner.platform_prompt SET notice_id = %s, notice_covers = %s::uuid[], notice_turn = %s,"
    " notice_attempt = %s::uuid, notice_not_before = NULL, notice_registered_vm = NULL"
    " WHERE prompt_id = %s AND session_id = %s"
)
"""The notice a continuation registered with its turn answers, kept with its platform prompt and the identity of the
registration's attempt, not confirmed by the guest yet (`hand`; the primary key)."""
_UNBIND = (
    "UPDATE runner.platform_prompt SET notice_id = NULL, notice_covers = NULL, notice_turn = NULL,"
    " notice_attempt = NULL, notice_not_before = NULL, notice_registered_vm = NULL"
    " WHERE prompt_id = %s AND notice_id = %s"
)
"""The binding goes once the hub took the outcome or answered `404`, or the guest refused the registration (`unbind`;
the primary key), with its attempt, the hub's time of a refused report and the guest's confirmation."""
_REGISTERED = "UPDATE runner.platform_prompt SET notice_registered_vm = %s WHERE prompt_id = %s AND notice_id = %s"
"""The guest of that VM answered the registration of the bound continuation with `2xx` (`hand`, `again`; the primary
key)."""
_CONFIRMED = (
    "SELECT COALESCE(p.notice_registered_vm = s.vm_id, false), p.notice_attempt::text FROM runner.platform_prompt p"
    " LEFT JOIN runner.session s ON s.id = p.session_id WHERE p.prompt_id = %s AND p.notice_id = %s"
)
"""Whether the guest of the session's current VM confirmed the registration of the bound continuation, and the
identity of the attempt bound with it; no row once it is unbound (`again`; the primary keys of both tables)."""
_UNDECIDED = (
    "UPDATE runner.platform_prompt SET notice_attempt = %s::uuid WHERE prompt_id = %s AND notice_id = %s"
    " AND accepted_at IS NULL AND refused_at IS NULL AND COALESCE(notice_registered_vm = %s, false) = %s RETURNING 1"
)
"""The continuation is still bound to the notice, neither accepted nor refused, and confirmed by the guest of the VM
the registration goes to exactly as `again` read it; then the identity of the attempt about to be sent is bound, in the
same statement (`again`; the primary key)."""
_WAIT = (
    "UPDATE runner.platform_prompt SET notice_not_before = now() + make_interval(secs => %s)"
    " WHERE prompt_id = %s AND notice_id = %s"
)
"""The hub's `Retry-After` of a refused report of a bound continuation, kept with its binding (`report`; the primary
key)."""
_BOUND = (
    "SELECT notice_id::text, session_id::text, prompt_id::text, notice_covers::text[], notice_turn, created_at,"
    " EXTRACT(EPOCH FROM notice_not_before - now())::float8 FROM runner.platform_prompt WHERE notice_id IS NOT NULL"
    " AND (created_at, prompt_id) > (%s::timestamptz, %s::uuid) ORDER BY created_at, prompt_id LIMIT %s"
)
"""One page of the bound continuations after `Memory.bound_after`, in the order of their platform prompts, each with
the seconds left of the hub's time of a refused report (`bound`; the partial index `platform_prompt_notice`, a range on
its two columns)."""
_BOUND_LISTED = (
    "SELECT notice_id::text, session_id::text, prompt_id::text, notice_covers::text[], notice_turn, created_at,"
    " EXTRACT(EPOCH FROM notice_not_before - now())::float8 FROM runner.platform_prompt"
    " WHERE prompt_id = ANY(%s::uuid[]) AND notice_id IS NOT NULL"
)
"""The bindings of the platform prompts of the notices the hub lists, whatever page they are on, as `_BOUND` reads them
(`bound`; the primary key, at most the 100 notices of one listing, `contracts/api/device-notices.response.json`)."""
_FIRST = ("-infinity", "00000000-0000-0000-0000-000000000000")
"""Where the first page starts (`Memory.bound_after` None): before every platform prompt."""
_KEPT = (
    "SELECT notice_covers::text[], notice_attempt::text, refused_at IS NOT NULL, notice_attempts"
    " FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s AND accepted_at IS NULL FOR UPDATE"
)
"""The jobs kept with the prompt about to be registered, the attempt bound with it, whether the guest refused that one
and what each registration before named, while the guest has not accepted the prompt (`_keeping`; the primary key)."""
_SEND = (
    "UPDATE runner.platform_prompt SET notice_covers = %s::uuid[], notice_attempt = %s::uuid, refused_at = NULL,"
    " notice_unreported = %s::uuid, notice_attempts = %s WHERE prompt_id = %s AND session_id = %s"
)
"""The registration about to be sent (`_keeping`; the primary key), with its open report (`STORED`) and what it names.
The refusal of an earlier one, which `_KEPT` read, goes with the attempt it named."""
_LOCK = "SELECT xmin::text FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s FOR UPDATE"
"""Waits for a refusal the journal is storing (`acting.prompt_refused`), before it is read (`_store_answers`; the
primary key), and answers the version of the row, which tells whether that refusal was stored (`acting.RETRIES`)."""
_BACK = (
    "UPDATE runner.platform_prompt SET notice_covers = CASE WHEN accepted_at IS NOT NULL AND notice_attempts IS NULL"
    " THEN notice_covers ELSE %(covers)s::uuid[] END, notice_attempt = %(attempt)s::uuid,"
    " notice_attempts = CASE WHEN notice_attempts IS NOT NULL THEN %(attempts)s::jsonb END,"
    " refused_at = CASE WHEN %(refused)s AND accepted_at IS NULL THEN COALESCE(refused_at, now())"
    " WHEN notice_attempt IS NOT DISTINCT FROM %(attempt)s::uuid THEN refused_at END"
    " WHERE prompt_id = %(prompt)s AND session_id = %(session)s"
)
"""The guest refused the registration: the attempt before it is bound again, with its refusal where that still counts,
or the registration's own one without any, also without one that marked the row while none was bound (`_keeping`,
`HOLDS`; the primary key). What the refused registration named leaves `notice_attempts` again. While that
attempt is bound already, a refusal the row carries stays: the answer was stored before and only the reply to its
commit was lost, and the journal may have read that refusal since (Review 2 of #5599). Where none is bound before and
after, as for a guest that names none, this holds in a first run too, and releases no job: the list is empty, or the
refusal counts anyway. An acceptance read meanwhile that named its registration told what the prompt holds and ended
the list of attempts (`acting._MATCHED`), which this answer does not change."""
_KEEP = "UPDATE runner.platform_prompt SET notice_covers = %s::uuid[] WHERE prompt_id = %s AND session_id = %s"
"""The jobs the prompt holds (`_keeping`; the primary key), also when its acceptance was stored before the guest's
answer to the registration."""
_TAKEN = (
    "SELECT true, notice_covers::text[] FROM runner.platform_prompt WHERE prompt_id = %(prompt)s"
    " AND session_id = %(session)s AND accepted_at IS NOT NULL"
    " UNION ALL SELECT false, notice_covers::text[] FROM runner.platform_prompt WHERE session_id = %(session)s"
    " AND notice_covers IS NOT NULL AND notice_covers && %(covers)s::uuid[] AND prompt_id <> %(prompt)s"
    " AND accepted_at IS NOT NULL"
)
"""The prompts the session's guest accepted that are the notice's own (the primary key), or hold one of `covers` (the
partial index `platform_prompt_jobs` on the jobs, so the session's other prompts are not read), each with what it holds
where that was kept (`taken`)."""
_PENDING = (
    "SELECT prompt_id::text FROM runner.platform_prompt WHERE session_id = %(session)s AND notice_covers IS NOT NULL"
    " AND notice_covers && %(covers)s::uuid[] AND prompt_id <> %(prompt)s AND accepted_at IS NULL"
    " AND refused_at IS NULL"
)
"""The other prompts of the session that hold one of `covers` and were neither accepted nor refused (`pending`; the
partial index `platform_prompt_jobs` on the jobs, so the lock of the session's row is not held longer for a session
with a long history)."""
_UNREPORTED = (
    "SELECT notice_unreported::text, session_id::text, prompt_id::text, notice_covers::text[], created_at"
    " FROM runner.platform_prompt WHERE notice_unreported IS NOT NULL AND accepted_at IS NOT NULL"
    " AND (created_at, prompt_id) > (%s::timestamptz, %s::uuid) ORDER BY created_at, prompt_id LIMIT %s"
)
"""One page of the accepted prompts whose `delivered` the hub has not taken, after `Memory.unreported_after`
(`unreported`; the partial index `platform_prompt_unreported`, a range on its two columns)."""
_CLEAR = (
    "UPDATE runner.platform_prompt SET notice_unreported = NULL WHERE prompt_id = %s AND notice_unreported = %s::uuid"
)
"""The hub took the report or answered `404` (`cleared`; the primary key)."""
_DECIDED = (
    "SELECT p.accepted_at IS NOT NULL, p.refused_at IS NOT NULL, t.turn FROM (SELECT 1) AS one"
    " LEFT JOIN runner.platform_prompt p ON p.prompt_id = %(prompt)s AND p.session_id = %(session)s"
    " LEFT JOIN runner.session_turn t ON t.session_id = %(session)s"
)
"""Whether the guest accepted the continuation's platform prompt, whether it refused it (`refused_at`), and the
session's newest turn (`records.turn_of`), read in one statement and so in one snapshot (`settled`; both primary
keys): the journal writes the acceptance and the turn count in one transaction, so a statement between them never sees
the one without the other (#2335, Review 2 of #2335 finding 1)."""


async def bound(context: Any, listed: Collection[str] = ()) -> dict[str, Notice]:
    """The continuations bound to their notice and not settled with the hub yet (`hand`, `_BIND`), by the ID of their
    platform prompt: the bindings of the listed prompts `listed` (`_BOUND_LISTED`) and the next page of all of them
    (`_BOUND`, `BOUND_LIMIT`): what `run_once` settles, listed or not, also after a restart of the daemon. Only the IDs
    and the turn are kept, no text: the notice's text and line are empty here. The hub's time of a refused report kept
    with a binding (`_WAIT`) becomes the daemon's own (`Memory.not_before`) where the daemon holds none for it, as after
    a restart (Review 2 of #2335 at 80407f6, finding 7). Empty without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return {}
    kept = memory(context)
    after = kept.bound_after or _FIRST
    named: list[Any] = []
    async with deliverer.env.transaction() as conn:
        page = await (await conn.execute(_BOUND, (*after, BOUND_LIMIT))).fetchall()
        if listed:
            named = await (await conn.execute(_BOUND_LISTED, (sorted(listed),))).fetchall()
    kept.bound_after = (page[-1][5], str(page[-1][2])) if len(page) >= BOUND_LIMIT else None
    found: dict[str, Notice] = {}
    for ident, session, prompt, covers, turn, _created, wait in [*page, *named]:
        notice = Notice(str(ident), "early_stop", str(session), str(prompt), "", "", tuple(map(str, covers)), turn)
        found[notice.prompt_id] = notice
        if wait is not None and wait > 0 and notice.key not in kept.not_before:
            kept.not_before[notice.key] = _now() + float(wait)
    return found


async def unbind(context: Any, notice: Notice) -> None:
    """The continuation is no longer bound to the notice (`_UNBIND`)."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return
    async with deliverer.env.transaction() as conn:
        await conn.execute(_UNBIND, (notice.prompt_id, notice.id))


async def _waits(context: Any, notice: Notice, seconds: float) -> None:
    """The hub's time of a refused report of the bound continuation kept with its binding (`_WAIT`, `report`)."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return
    async with deliverer.env.transaction() as conn:
        await conn.execute(_WAIT, (seconds, notice.prompt_id, notice.id))


async def unreported(context: Any) -> list[Notice]:
    """The next page (`BOUND_LIMIT`, as `bound`) of the notices of `STORED` whose prompt the guest accepted and whose
    `delivered` the hub has not taken, each with the `covers` its prompt holds: what `run_once` reports, listed or not,
    also after a restart of the daemon. Only the IDs are kept: text and line are empty here. Empty without a
    deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return []
    kept = memory(context)
    async with deliverer.env.transaction() as conn:
        values = (*(kept.unreported_after or _FIRST), BOUND_LIMIT)
        page = await (await conn.execute(_UNREPORTED, values)).fetchall()
    kept.unreported_after = (page[-1][4], str(page[-1][2])) if len(page) >= BOUND_LIMIT else None
    return [
        Notice(ident, "pull", session, prompt, "", "", _own_covers(ident, covers))
        for ident, session, prompt, covers, _created in page
    ]


async def cleared(context: Any, notice: Notice) -> None:
    """The hub took the `delivered` of the notice of `STORED`: its report is no longer open (`_CLEAR`)."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return
    async with deliverer.env.transaction() as conn:
        await conn.execute(_CLEAR, (notice.prompt_id, notice.id))


def _own_covers(ident: str, covers: Iterable[str] | None) -> tuple[str, ...]:
    """The `covers` kept with the prompt of the notice `ident`, which itself always comes first, as the hub reads a
    report (`agent_hub.notices.pull.outcome`); the notice alone where none are kept."""
    return ident, *(item for item in covers or () if item != ident)


async def settled(context: Any, notice: Notice) -> str | None:
    """The outcome of a continuation registered with its turn (`REGISTERED`): `delivered` once the guest accepted it
    (`credentials.acting.prompt_accepted` marks its platform prompt, whatever attempt it took); `held` once the guest
    refused it for any reason (`credentials.acting.prompt_refused`: `delivery_failed`, or `unregistered` when it
    withdrew it; Review 1 of #2335, finding 4) in a refusal that names the attempt bound with it or none (Review 2 of
    #2335 at 25f020d, finding 3), or once a newer turn began without it - the guest accepts it only at its turn, so it
    withdrew it or will (`agent_guest.prompts`); None while none of these. One statement reads all three (`_DECIDED`).
    None without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None or notice.turn is None:
        return None
    async with deliverer.env.transaction() as conn:
        cur = await conn.execute(_DECIDED, {"prompt": notice.prompt_id, "session": notice.session_id})
        row = await cur.fetchone()
    if row is None:
        return None
    accepted, refused, newest = row
    if accepted:
        return DELIVERED
    if refused:
        return HELD
    return HELD if (newest or 0) != notice.turn else None


async def taken(context: Any, notice: Notice) -> tuple[str, ...]:
    """What of the notice's `covers` its session took before, in their order: the guest accepted a prompt that held it
    (`credentials.acting.prompt_accepted` marks the platform prompt). The hub lists it again when the `delivered` was
    lost - the report failed and the listing ended with the session's turn, the daemon restarted, or the guest's answer
    to the registration never came - and a new hand-over cannot tell it: the guest refuses an accepted prompt
    (`state_conflict`), so the notice would be reported `held` at every turn end and never leave the hub's list, and
    under another prompt ID the session would do the same work twice.

    A kind of `JOBS` finds each of its jobs in the prompt that held it (`notice_covers`), also when the hub lists
    it under another ID by now, because the oldest job of that prompt ended (#4699). Of a kind of `STORED` the answer is
    what its own prompt holds, also where the hub's `covers` changed since: the marks of the rows the handed text named.
    Of every other kind, and of a prompt handed before the list was kept, only the ID is known, which the item that
    names the prompt stands for: an item that arrived later stands in `covers` under the same prompt ID, so the hub
    lists every other one again. Empty without a deliverer."""
    deliverer = deliverer_for(context)
    if deliverer is None:
        return ()
    several = notice.kind in JOBS
    values = {
        "prompt": notice.prompt_id,
        "session": notice.session_id,
        "covers": list(notice.covers) if several else [],
    }
    async with deliverer.env.transaction() as conn:
        rows = await (await conn.execute(_TAKEN, values)).fetchall()
    if rows and notice.kind in STORED:
        return _own_covers(notice.id, rows[0][1])
    held = {notice.id} if any(own and not (several and covers) for own, covers in rows) else set()
    for _own, covers in rows:
        held.update(covers or () if several else ())
    return tuple(item for item in notice.covers if item in held)


async def pending(context: Any, notice: Notice) -> bool:
    """Whether the notice waits because another prompt that holds one of its jobs was registered, and the runner has
    read neither its acceptance nor its refusal: the hub names the jobs anew once the oldest of that prompt ended, and
    after a restart of the daemon nothing else tells that the guest may hold them. Handed under a second prompt ID the
    session would do a job twice. The notice's own prompt holds nothing up: the guest takes one prompt ID once. A new
    job of the notice waits with it: the hub's text holds all its jobs, and the device writes none (ADR-3486,
    consequences).

    It waits as long as the session works, since a prompt waits at the guest for the end of the turn without limit, and
    `PENDING_S` of rest in all (`Memory.waits`): the rests between its turns add up, so a busy session holds its jobs no
    longer than one that rests. That time belongs to the prompt waited for, not to the notice: once the oldest job of
    the notice ends the hub lists the others under another ID, and the wait goes on. A daemon that restarts begins it
    anew. The journal's acceptance or refusal ends the wait at once (`session_state`).

    The session's row is locked while its state is noted: the journal changes that state under the same lock and takes
    the time of its report there (`noted`), so an older state never replaces a newer one (`Wait.seen`)."""
    deliverer = deliverer_for(context) if notice.kind in JOBS else None
    if deliverer is None:
        return False
    values = {"prompt": notice.prompt_id, "session": notice.session_id, "covers": list(notice.covers)}
    async with deliverer.env.transaction() as conn:
        session = await records.get(conn, notice.session_id, lock=True)
        prompts = [str(row[0]) for row in await (await conn.execute(_PENDING, values)).fetchall()]
        resting = session is not None and session.state in RESTING
        waits = [_wait(context, notice, prompt) for prompt in prompts]
        rested = [wait.seen(resting, _now()) for wait in waits]
    for wait in waits:
        wait.holds = wait.holds or wait.rested < PENDING_S
    return bool(prompts) and (not resting or min(rested) < PENDING_S)


def _wait(context: Any, notice: Notice, prompt: str) -> Wait:
    """The wait for the prompt, begun and logged with the first notice that waits for it (`pending`)."""
    waits = memory(context).waits
    if prompt not in waits:
        waits[prompt] = Wait(notice.session_id)
        _line(context, f"notice_waits id={notice.id} prompt_id={prompt}")
    return waits[prompt]


def noted(context: Any, session: records.LocalSession, decided: str | None) -> Callable[[], None]:
    """What the guest's report changes in the waits (`observed`), to be run once the journal's transaction is committed
    (`session_state`), with the time of the report: the caller holds the lock of the session's row now."""
    return functools.partial(observed, context, session, decided, _now())


def observed(context: Any, session: records.LocalSession, decided: str | None, at: float) -> None:
    """The guest reported on the session at `at` (`noted`): its waits learn whether it rests, and end with the session
    or with the prompt `decided` that the guest accepted or refused. A session that begins to rest wakes the loop, which
    then sleeps no longer than to the end of the wait (`_pause`). A fetch that read a newer state meanwhile stays in the
    right (`Wait.seen`)."""
    kept = getattr(context, ATTRIBUTE, None)
    if not isinstance(kept, Memory):
        return
    for prompt, wait in list(kept.waits.items()):
        if wait.session_id != session.id:
            continue
        if prompt == decided or session.state in records.FINAL:
            del kept.waits[prompt]
            continue
        worked = wait.since is None
        wait.seen(session.state in RESTING, at)
        if worked and wait.since is not None:
            wake(context)


def _now() -> float:
    return asyncio.get_running_loop().time()


async def report(context: Any, notice: Notice, outcome: str, *, stored: bool = False) -> None:
    """`POST /v1/device/notices/{id}` once per outcome (package docstring, "Outcome"). The outcome counts as told only
    when the hub took it (`2xx`) or answered that the notice is no longer open (`404 not_found`); any other refusal, and
    a hub that cannot be reached, is told again with a later fetch - after a refusal that names `Retry-After` (`429`,
    `5xx`) not before the hub's time has passed, which for a continuation bound to its notice in the runner's store
    (`stored`) is also kept with the binding (`_WAIT`), so a restart of the daemon keeps it."""
    sync = runtime(context)
    kept = memory(context)
    key = notice.key
    if sync is None or kept.reported.get(key) == outcome or _now() < kept.not_before.get(key, 0.0):
        return
    kept.tried.add(key)
    body = {"kind": notice.kind, "outcome": outcome, "session_id": notice.session_id, "covers": list(notice.covers)}
    try:
        await sync.client.request("POST", f"{TARGET}/{notice.id}", body)
    except HubRefusal as refused:
        _line(context, f"report_refused id={notice.id} code={refused.code}")
        if refused.status != 404:
            if refused.retry_after is not None:
                kept.not_before[key] = _now() + refused.retry_after
                if stored:
                    await _waits(context, notice, float(refused.retry_after))
            return
    except HubTransportError as failed:
        _line(context, f"report_failed id={notice.id} error={type(failed).__name__}")
        return
    if outcome == DELIVERED:
        kept.told.append(notice)
    kept.reported[key] = outcome
    kept.delivered.pop(key, None)
    kept.unreported.pop(key, None)
    kept.tries.pop(key, None)
    kept.not_before.pop(key, None)


async def run_once(context: Any) -> int:
    """One fetch: every notice handed and its outcome reported; the number of notices the hub listed. A notice handed
    whose `delivered` the hub has not taken yet is only reported again, never handed again; one of `REPORT_UNLISTED`
    also after the hub no longer lists it (`Memory.unreported`). A continuation bound to its notice (`bound`, the
    runner's store) is settled by its acceptance, listed or not, registered once more while it is listed and not settled
    (`again`), and its outcome is reported until the hub took it; only then is it unbound (`_told`). A listed notice
    whose platform prompt is bound is never handed again, whatever page of `bound` its binding is on. The open reports
    of the runner's store follow (`_report_stored`), then those this daemon alone remembers. A failure of one notice is
    logged and ends only that notice's round. Jobs a report left over are fetched again at once (`_follow`)."""
    kept = memory(context)
    for wait in kept.waits.values():
        wait.holds = False  # before the fetch, so one that fails never makes the loop spin (`_pause`)
    notices = await fetch(context)
    if notices is None:
        return 0
    kept.tried.clear()
    kept.told.clear()
    given = tuple(kept.unreported.values())  # the hub made this listing before it took any of their reports
    listed = {notice.key for notice in notices}
    prompts = {notice.prompt_id for notice in notices if notice.kind in IDLE_ONLY}
    try:
        await _store_answers(context)
        held_over = await bound(context, prompts)
    except Exception as exc:  # the runner's store: nothing is handed this round, the next fetch reads it again
        _line(context, f"bound_failed error={type(exc).__name__}")
        return len(notices)
    keep = listed | set(kept.unreported) | {binding.key for binding in held_over.values()}
    for gone in [key for key in kept.reported if key not in listed]:
        del kept.reported[gone]
    kept.delivered = {key: handed for key, handed in kept.delivered.items() if key in keep}
    now = _now()  # a refusal's time is kept whatever page its binding is on, until it passed
    for gone in [key for key, until in kept.not_before.items() if key not in keep and until <= now]:
        del kept.not_before[gone]
    for notice in notices:
        try:
            if notice.key in kept.delivered or notice.prompt_id in held_over or not _overlaps(kept, given, notice):
                await _listed(context, kept, notice, held_over.get(notice.prompt_id))
        except Exception as exc:  # this notice only: the next fetch carries it again
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")
    await _settle_unlisted(context, kept, prompts, held_over)
    await _report_stored(context, kept)
    await _report_unlisted(context, kept, listed)
    _follow(context, kept, notices)
    return len(notices)


async def _store_answers(context: Any) -> None:
    """Store what the guest's answers tell of its prompts (`Memory.unstored`): right after an answer (`_keeping`), and
    when that failed before the notices of a fetch, which the next failure ends (`run_once`), and before each further
    hand-over (`_listed`). So no job the guest may hold is handed under another prompt ID meanwhile.

    A refusal read while the registration was under way (`acting.RETRIES`) is stored with the guest's answer to it, only
    once the journal committed it: one rolled back counts for nothing, and the journal may read it again. Where the
    attempt before is not bound again, its refusal counts for nothing either (`HOLDS`). The journal marked no row
    then and sent no `NOTIFY` (`session_state`), so the fetch is woken here, once per such refusal: one stored before
    the registration woke it already."""
    kept = memory(context)
    deliverer = deliverer_for(context) if kept.unstored else None
    if deliverer is None:
        return
    for (prompt, session), answer in list(kept.unstored.items()):
        late = False
        async with deliverer.env.transaction() as conn:
            if answer.earlier is None:
                await conn.execute(_KEEP, (answer.covers, prompt, session))
            else:
                attempt, refused = answer.earlier
                # a refusal being stored comes first, and one that was rolled back left no version of the row
                row = await (await conn.execute(_LOCK, (prompt, session))).fetchone()
                retry = RETRIES.get(prompt)
                read = retry is not None and retry.bound == attempt and row is not None and row[0] in retry.refused
                late = read and not refused
                counts = refused or late
                values = {"covers": answer.covers, "attempt": attempt, "refused": counts, "prompt": prompt}
                attempts = Jsonb(answer.attempts)
                await conn.execute(_BACK, {**values, "attempts": attempts, "session": session})
        del kept.unstored[prompt, session]
        RETRIES.pop(prompt, None)
        if late:
            wake(context)


def _follow(context: Any, kept: Memory, notices: Collection[Notice]) -> None:
    """Fetch once more at once when the `delivered` of a part of a listed notice was told (`report`): this round
    handed nothing of the rest - the session had the part before (`taken`), or the notice waited for that report
    (`_overlaps`) -, and the hub lists the rest under a prompt of its own only now. Once per report
    (`Memory.followed`)."""
    kept.followed = {
        (item, session)
        for item, session in kept.followed
        if any(session == notice.session_id and item in notice.covers for notice in notices)
    }
    got = {(told.session_id, item) for told in kept.told for item in told.covers}
    for told in kept.told:
        left = any(
            _shares(told, notice) and any((notice.session_id, item) not in got for item in notice.covers)
            for notice in notices
        )
        if left and told.key not in kept.followed:
            kept.followed.add(told.key)
            wake(context)


async def _listed(context: Any, kept: Memory, notice: Notice, binding: Notice | None) -> None:
    """One notice the hub lists (`run_once`): reported again when handed before, settled - or registered once more -
    when its platform prompt is bound (`binding`), `delivered` without a hand-over when the session took it or some
    of what it covers before (`taken`; then for exactly that), left for a later fetch while another prompt may still
    bring one of its jobs (`pending`), else handed; a `REGISTERED` hand-over is reported only once settled."""
    if notice.key in kept.delivered:
        # as it was handed: an older item that arrived late may stand in `covers` by now, and the session has not got it
        notice = kept.delivered[notice.key]
        outcome: str | None = DELIVERED
    elif binding is not None:
        outcome = await settled(context, notice)
        if outcome is None:
            await again(context, notice)
    else:
        await _store_answers(context)  # of a notice of this fetch whose storing failed: it may hold one of these jobs
        waits = await pending(context, notice)  # before `taken`, so a prompt accepted between the two is seen there
        had = await taken(context, notice)
        if had:
            # exactly what the session got: the hub lists every other item again under a prompt of its own
            notice, outcome = replace(notice, id=notice.id if notice.id in had else had[0], covers=had), DELIVERED
        elif waits:
            return
        else:
            outcome = await hand(context, notice)
        if outcome == REGISTERED:
            outcome = None
        else:
            _delivered(kept, notice, outcome)
    if outcome is not None:
        await report(context, notice, outcome, stored=binding is not None)
        await _told(context, kept, notice, outcome, binding)


def _overlaps(kept: Memory, given: Iterable[Notice], notice: Notice) -> bool:
    """The notice of other tasks' notes, or the prompt of the coordinator's jobs (ADR-3486), covers one the session
    already got in a notice whose `delivered` the hub has not taken yet, or had not when it made this listing (`given`,
    taken in this round): it waits, since once the hub took that report it lists only what the session did not get, and
    a report given up (`UNREPORTED_TRIES`) holds it no longer."""
    return notice.kind in ("note", "coordinator") and any(
        _shares(earlier, notice) for earlier in (*given, *kept.unreported.values())
    )


def _shares(one: Notice, other: Notice) -> bool:
    """Both notices are of one kind and for one session, and cover an item in common."""
    same = one.kind == other.kind and one.session_id == other.session_id
    return same and not set(one.covers).isdisjoint(other.covers)


def _delivered(kept: Memory, notice: Notice, outcome: str) -> None:
    if outcome == DELIVERED:
        kept.delivered[notice.key] = notice
        if notice.kind in REPORT_UNLISTED:
            kept.unreported[notice.key] = notice


async def _told(context: Any, kept: Memory, notice: Notice, outcome: str, binding: Notice | None) -> None:
    """A bound continuation whose outcome the hub took (`report`) is unbound (`binding`, as `bound` read it), and the
    open report of a `delivered` of `STORED` ends (`cleared`); one the hub has not taken stays and is reported again
    with a later fetch."""
    if kept.reported.get(notice.key) != outcome:
        return
    if binding is not None:
        await unbind(context, binding)
    elif outcome == DELIVERED and notice.kind in STORED:
        await cleared(context, notice)


async def _settle_unlisted(context: Any, kept: Memory, prompts: set[str], held_over: Mapping[str, Notice]) -> None:
    """Every bound continuation on the page `bound` read whose platform prompt the hub no longer lists (`prompts`; the
    session took it and works, a newer turn began, or the daemon restarted after the hub stopped listing it): settled
    and reported once per cycle of `BOUND_LIMIT` (one fetch more than there are full pages), until the hub took the
    outcome or answered `404` (`_told`). Nothing counts these reads and nothing gives the binding up: a settled outcome
    waits through any number of the hub's refusals and `Retry-After` times, and an unsettled one is kept until the guest
    decides it, the session begins a newer turn, or the task's wipe removes its row (`REGISTERED`; Review 2 of #2335 at
    80407f6, finding 8). A failure of one ends only its round."""
    for prompt, notice in held_over.items():
        if prompt in prompts:
            continue
        try:
            outcome = await settled(context, notice)
            if outcome is not None:
                await report(context, notice, outcome, stored=True)
                await _told(context, kept, notice, outcome, notice)
        except Exception as exc:
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")


async def _report_stored(context: Any, kept: Memory) -> None:
    """The `delivered` of every notice on the page `unreported` read, listed or not, unless this fetch tried it already
    (`Memory.tried`): reported with every fetch until the hub took it or answered `404`, by no count given up (rule
    E-76). The hub's `Retry-After` is kept by the daemon alone here, so after a restart one report may come earlier. A
    read that fails ends this part, a report that fails only its own."""
    try:
        page = await unreported(context)
    except Exception as exc:  # the runner's store: the next fetch reads it again
        _line(context, f"unreported_failed error={type(exc).__name__}")
        return
    for notice in page:
        if notice.key in kept.tried:
            continue
        try:
            await report(context, notice, DELIVERED)
            await _told(context, kept, notice, DELIVERED, None)
        except Exception as exc:
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")


async def _report_unlisted(context: Any, kept: Memory, listed: set[Key]) -> None:
    """The `delivered` of every handed notice of `REPORT_UNLISTED` the hub has not taken and no longer lists under its
    ID, at most `UNREPORTED_TRIES` times. The hub may still list its jobs under another ID, as after a report of only
    some jobs of a prompt (`taken`): what this fetch tried already is not tried again (`Memory.tried`), and while the
    hub's own time of a refusal runs (`Memory.not_before`) nothing is sent, counted or given up, however often
    something else wakes the fetch. A failure of one ends only its report."""
    for key, notice in list(kept.unreported.items()):
        if key in listed or key in kept.tried or _now() < kept.not_before.get(key, 0.0):
            continue
        kept.tries[key] = kept.tries.get(key, 0) + 1
        if kept.tries[key] > UNREPORTED_TRIES:
            # the hub keeps refusing it: given up, so the memory stays bounded (`UNREPORTED_TRIES`)
            del kept.unreported[key], kept.tries[key]
            kept.delivered.pop(key, None)
            kept.not_before.pop(key, None)
            _line(context, f"report_given_up id={notice.id}")
            continue
        try:  # no longer listed (the session took the prompt and works): the delivery still reaches the hub
            await report(context, notice, DELIVERED)
            await _told(context, kept, notice, DELIVERED, None)
        except Exception as exc:
            _line(context, f"notice_failed id={notice.id} error={type(exc).__name__}")


def _wake(context: Any) -> asyncio.Event:
    found = getattr(context, WAKE_ATTRIBUTE, None)
    if not isinstance(found, asyncio.Event):
        found = asyncio.Event()
        setattr(context, WAKE_ATTRIBUTE, found)
    return found


@at_once
async def hint(context: Any, _hint: Mapping[str, object]) -> None:
    """The hint `notice_now {}`: the notices are fetched at once (`run`). It carries nothing and is never trusted."""
    wake(context)


def wake(context: Any) -> None:
    """Fetch the notices at once (`run`): for the hint, once the guest accepted or refused a prompt a notice may wait
    for (`tasks.listen`, `_store_answers`), and for the jobs a report left over (`_follow`)."""
    _wake(context).set()


def _pause(context: Any) -> float:
    """The seconds the loop sleeps without a `wake`: to the end of the first wait of a resting session (`pending`), at
    most the tick. One that ended during the newest fetch, after that had left its notice (`Wait.holds`), is followed by
    another fetch at once. Any other wait that ended shortens nothing: its notice was handed, or is not listed now."""
    now = _now()
    left = [(wait.left(now), wait.holds) for wait in memory(context).waits.values()]
    return min([events.TICK_S, *(max(seconds, 0.0) for seconds, holds in left if holds or seconds > 0)])


async def run(context: Any) -> None:
    """The loop of the daemon task `notices`: a fetch with every `wake`, at the end of a wait for another prompt
    (`_pause`), and for a lost wake with the conflict watch's tick (`events.TICK_S`). A failing fetch is logged and the
    loop goes on."""
    woken = _wake(context)
    while not context.stopping.is_set():
        await events.until(context, woken, _pause(context))
        woken.clear()
        try:
            await run_once(context)
        except Exception as exc:
            _line(context, f"tick_failed error={type(exc).__name__}")
