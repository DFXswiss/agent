"""Whose personal connection an operation uses (KONZEPT A15 and E-19, ADR-070; 05-runner.md section 12 step 3).

A personal connection must never be used on behalf of another person. Several people may write in one task (shared
sessions), so an operation never uses the task owner's connection as such: it uses the connection of the person
whose instruction started the session's current turn - the **acting user** - and nobody else's. This module is the
only place that decides it and the only place that opens a personal credential for an operation (a structural test
keeps it so).

- `PERSONAL_KINDS`: the credential kinds that are one person's own connection and that operations of a session use:
  `github` (every `github.*` type, `needs`). The other kinds are no connection a session uses on behalf of someone:
  `mailbox` and the login kinds are opened for the verified user of that user's own device request
  (`login.requests`); a `mailbox` record its owner released to a workgroup is opened by `mail.find` for the sessions
  of that workgroup, because its owner switched that on (`agent_runner.mail`, ADR-099 section 3); the model access
  is the session's model access chosen at its start, whose consumption the
  organisation carries (A15; the model gateways and quota reads of `model`/`quota`).
- **Turn** (`prompt_accepted`, `turn_ended`; the observer `credentials/session_state.py`, which runs in the journal
  transaction in the guest's order): the verified author of an accepted prompt (`runner.prompt_event.author_id`, set
  by the inbox from the signed event; only users and their agents author prompts, and an agent's prompt counts as its
  user's, ADR-082) becomes the acting user of the main session when no turn is open; a second prompt in the same
  open turn (no `idle` since) by another or an unknown author makes it unknown (NULL) until the next turn. `idle`
  closes the turn; the last acting user stays for what the turn still journals.
- **Typed turn** (KONZEPT E-58, ADR-680; amends E-52/ADR-484 and ADR-544): text typed straight into a main session's
  pane is accepted under a fresh prompt ID that names no prompt event, delivery or platform prompt (`typed_writers`).
  Only a person's terminal attached with `write` access can type into that pane (the guest types only registered
  prompts; a reader's tmux client takes no keys; the sandbox cannot reach the root tmux server, and the image refuses
  `TIOCSTI`, `dev.tty.legacy_tiocsti = 0`), and the device
  records each such connection with the person its signed request acts for (`terminal.writers`). The **window** of a
  typed turn runs from `TYPED_MARGIN` before the session's previous acceptance of a person's prompt or typed text
  until now: `session.accepted_at` is the earlier of the guest's time of that record (`at`, so a journal that lagged
  behind does not shorten the window) and the device's time, and an acceptance of a prompt the platform wrote (a
  continuation, a notice), a foreign typed turn and a typed turn that names nobody while its window had writers do
  not move it, because text a person queued may be submitted after them. The typed turn
  acts for a person - exactly as a signed prompt of that person would - only when the guest marked the acceptance
  `keyed` (a write client of the pane sent keys just before the hook, `agent_guest.attach.keyed`: a process of the
  session that calls the hook itself is never keyed), exactly one person held a `write`
  terminal in the window, that person's terminal had attached by the guest's time of the acceptance (`CLOCK_SKEW`)
  and was open when the runner took it or ended at most `PRESENT_SKEW` before (nobody can press Enter on a pane
  without a terminal on it), and the verified log still gives that person `wg:write` on the session's workgroup
  (`still_acting`, as for every person remembered from earlier). A terminal that attached later still counts in the
  window, so it can only make the turn nobody's. Two or more persons, nobody (text typed by another way, such as a
  test hook), a person whose terminal had ended or attached only afterwards, or a person who no longer writes there:
  nobody (NULL), as before. A prompt ID that is no UUID or names a prompt of another session is audited as a typed
  turn of nobody and moves no window. While a prompt the guest typed into the pane is not accepted (a delivery
  `typed`, one `failed` in the window, a prompt the platform wrote in the window), a typed turn is nobody's too: the
  guest refuses such text as typed text only for a while (`agent_guest.delivery.WITHDRAWN_SECONDS`), and Claude Code
  may submit it later under a fresh prompt ID. The rule of the open turn above applies unchanged.
  Each typed turn becomes the audit row `session.typed_turn {triggered_by, writers}` (`typed_turn`, written by the
  observer): the person it acts for after all of it, and how many persons held a `write` terminal in its window -
  never its text.
- **Turn of a child session** (`instruction_accepted`, ADR-088 section 1): a child's prompts are the instructions of
  its parent (`runner.subagent_instruction`, prompt ID = operation ID), one per turn. When the child accepts one, the
  acting user of that instruction's operation (`subagent.request` or `subagent.instruct`, the person who instructed
  the parent's turn) becomes the acting user of the child's turn; a prompt ID that names no delivered instruction of
  this child makes it unknown. An instruction still waiting for its turn changes nothing, and neither does a
  repeated acceptance of an instruction older than one the child already accepted.
- **Continuation by the platform** (HOT-28): a continuation prompt the runner writes itself for an interrupted turn
  (`billing.pause` after a credit, `model.fallback` after a move to another model access or the end of a model
  wait; both survive a restart of the daemon in their pause rows) is no new instruction of a person, but it continues
  the turn of one. The pause records the acting user of the interrupted turn (`TURN_ACTOR`: the session's
  `turn_actor` when the pause is recorded, NULL when that turn had none); before the prompt is handed to the guest,
  `continuation` stores that person with the prompt (`runner.platform_prompt`). Its `prompt_accepted` then makes
  that person the acting user, exactly like the prompt of the turn it continues - once (`accepted_at`), only for the
  session it was written for; the sender line stays the platform's (`prompts.speaker`). `continued(...)` is its
  audit row `session.continued`, naming the person taken over (`triggered_by`). The continuation after a model rate
  limit (`model.retry`, FIX-02, cause `retry`) and the renewal sentence after a refused model access
  (`model.fallback`, HOT-26, cause `model`; HOT-51 point 7) have no pause row: they take the session's `turn_actor`
  when they are handed over (`turn_actor`; it stays after `idle`). Without this the continued turn had no acting user,
  and a GitHub operation the person had asked for was refused with `NO_ACTOR`. Every prompt the runner writes itself
  goes through `continuation` (a structural test keeps it so).
- **Still acting** (ADR-070, ADR-089): the person a continuation or background GitHub work of the platform acts for
  (the session's `turn_actor`, a pause's recorded person, the chooser of a working mode) is remembered from an earlier
  turn, so it is checked again when it is used: `still_acting` keeps that person only while the verified log of the
  session's organization gives them `wg:write` on the session's workgroup, or they are a support person while the
  workgroup is released to support with `write` (ADR-096); otherwise the platform acts for nobody - the continuation
  is stored without a person and the branch keeper and the moved-target check use no personal connection. A repeated
  hand-over of a continuation the guest has not accepted yet stores the person of its own check (`continuation`). Every
  caller of `continuation` passes its person through `still_acting` first (a structural test keeps it so), in the
  transaction that stores it, and names the checked person in `session.continued`: rights, credentials and audit name
  the same person.
- `stamp(conn, session)`: the acting user at the receipt of an operation request (journal handler) and of a forwarded
  read (ADR-089): the turn's acting user of a main session; of a child session (`depth` > 0) the acting user of its
  turn once it accepted an instruction, before that (and for a child older than the instructions) the acting user of
  the `subagent.request` that started it - children inherit the person who instructed their parent's turn. The stamp
  is stored with the operation and never changes: a held operation keeps it, whoever writes later.
- `cached_version(conn, operation, kind)`: the version of the acting user's cached credential (None without an acting
  user or record); `opened(context, operation, kind)`: its decrypted body for one use - `CredentialUnavailable
  ("no_actor")` without an acting user, so nothing is ever opened for an operation whose acting user is unknown, and
  `CredentialUnavailable("shared")` for a copy of the operator's GitHub token held by anybody but the operator's user
  (`github.operator.foreign_copy`; stored while several users could be approved), and `CredentialUnavailable
  ("app_form")` for a `github` body in the App form (ADR-681 section 1: a person's own record never holds a GitHub
  App, such a record does not open for an operation). A body without `token` (the App form of a company record) is
  never a foreign copy.

GitHub identities (KOR-47, ADR-078): the acting user may hold several own `github` records beside the primary one,
and a task may act with a company record of its organization (`github.identity` decides which one, with the acting
user as the human of ADR-078 section 2). Every opening of a GitHub identity record for an operation goes through here
as well:

- `opened_identity(context, operation, record)`: the body of an identity record (`credentials.identities`) for one
  use. A personal record (`owner_kind` `user`) opens only when its owner is the acting user (and is no foreign copy of
  the operator's token); a company record (`org`) is no personal connection - whether the acting user may use it is
  decided by `github.identity.usable` from the verified membership log - and opens for any operation with an acting
  user. `CredentialUnavailable` (`no_actor`, `not_actor`, `shared`, `app_form` for a personal record in the App form,
  or the opening's own reason) otherwise.
- `primary_record_id(conn, operation)`: the record ID of the acting user's cached primary record (None without one).
- `attribution(context, user)`: `(GitHub account ID, login)` of a person's own primary `github` record, for naming
  that person as a co-author of a commit (`Co-authored-by`). This is **attribution, not use of the connection**: only
  the account ID and login leave this function, never the token; nothing is sent with it. None without a record, for
  a body without a valid account ID and login, and for a copy of the operator's token (`source:"operator"`, or a
  foreign copy).
- `instructors(conn, task_id)`: the verified authors of the task's delivered prompts that are still stored on this
  device (`prompt_event.author_id`, deliveries `typed` or `accepted`), newest prompt first, each once - the humans
  that may be named as co-authors (the task owner through the prompt that created the task). Prompt events are pruned
  a day after their delivery except the earliest accepted one of each task (`prompts.retention`), so a person whose
  prompts are all pruned can no longer be named.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg import AsyncConnection

from agent_runner.credentials import cache, identities
from agent_runner.credentials.identities import Identity
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import app, operator
from agent_runner.orgs.book import book_for
from agent_runner.sync.http import HubRefusal
from agent_runner.terminal import attached, writers

PERSONAL_KINDS = frozenset({"github"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
MAX_ACCOUNT_ID = 9_007_199_254_740_991
DELIVERED = ("typed", "accepted")
NO_ACTOR = (
    "This instruction cannot be attributed to exactly one person, so no personal GitHub connection is used. Ask the"
    " person who wants the GitHub action to write the request again."
)
TURN_ACTOR = "(SELECT s.turn_actor FROM runner.session s WHERE s.id = %s)"
"""SQL of the acting user of a session's turn (parameter: the session ID), recorded with a pause."""
CONTINUED = "session.continued"
CAUSES = frozenset({"credit", "model", "retry", "branch", "mode"})
"""The causes of a prompt the runner writes itself: a credit or model pause, a model retry, the branch keeper's notice
(`github.keeper`) and the wake of a working mode's driver (`modes.drivers.wake`, migration `0064_mode_wake`)."""
TYPED_TURN = "session.typed_turn"
TYPED_MARGIN = writers.MARGIN
"""How far before the session's previous acceptance a `write` terminal still counts for the next typed turn (module
docstring, "Typed turn"): text typed while the previous acceptance was on its way through the guest's hook."""
PRESENT_SKEW = "2 minutes"
"""How long before the runner takes a typed turn's acceptance the named person's terminal may have ended (module
docstring, "Typed turn"): the way of the acceptance through the journal. A person whose terminal ended earlier, or
who never held one, cannot have pressed Enter for it."""
CLOCK_SKEW = "10 seconds"
"""How much later than the guest's time of a typed turn's acceptance the named person's terminal may have attached
(the guest's clock against the device's): a terminal that attached after the acceptance cannot have typed it."""
MAX_WRITERS = 1000
"""The highest number of writers an audit row names (its detail schema's bound)."""


class Acting(Protocol):
    """What the decision needs of an operation (`operations.records.Operation`)."""

    @property
    def type(self) -> str: ...

    @property
    def actor_id(self) -> str | None: ...


class Session(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def depth(self) -> int: ...


def needs(op_type: str) -> str | None:
    """The personal credential kind an operation type uses (None: none)."""
    return "github" if op_type.startswith("github.") else None


@dataclass(frozen=True)
class Typed:
    """The acceptance of a typed turn (module docstring, "Typed turn"): the acting user of the turn after it (`actor`,
    None: nobody) and how many persons held a `write` terminal on the pane in its window (`writers`)."""

    actor: str | None
    writers: int


@dataclass(frozen=True)
class Held:
    """The `write` terminals of a typed turn (`typed_writers`): every person who held one in the turn's window
    (`window`) and those of them whose connection had started by the acceptance and was open when the runner took it
    - a row of this daemon run without an end while this daemon relays a terminal of the session
    (`terminal.attached`), so a row whose end could not be stored or of an earlier run never counts as there - or
    ended at most `PRESENT_SKEW` before (`present`), each once, sorted; `foreign` when the prompt ID is no UUID or
    names a prompt of another session (a forged or misrouted acceptance: nobody acts in it, and it moves no window);
    `unsettled` while the guest typed a prompt into this session's pane that was not accepted (a delivery `typed`, one
    `failed` in the window, a prompt the platform wrote handed over in the window - its latest hand-over,
    `platform_prompt.handed_at` - and not accepted): Claude Code may submit its
    text later as typed text, which then is nobody's (ADR-680 decision 3)."""

    window: list[str]
    present: list[str]
    foreign: bool
    unsettled: bool = False


def guest_time(value: object) -> datetime | None:
    """The guest's time of a journal record body (`at`, a contract time: `crypto.encoding.parse_time`), None when it is
    none."""
    try:
        return parse_time(value)
    except CryptoError:
        return None


async def typed_writers(
    conn: AsyncConnection[Any], session_id: str, prompt_id: str, accepted: datetime | None = None
) -> Held | None:
    """The `write` terminals of the main session's pane for a typed turn accepted at `accepted` (the guest's time; None:
    unknown) (module docstring, "Typed turn"): the window runs from `TYPED_MARGIN` before the session's previous
    acceptance of a person's prompt or typed text (`session.accepted_at`) until now (`terminal.writers`); a terminal
    that attached after the acceptance counts in the window but is never present. A typed turn is what the journal
    reports as `typed_prompt` (`sessions.journal.turn_reason`): a main session's acceptance of a prompt ID that names
    no delivery of this session and no prompt the platform wrote for it; one that is no UUID or names a prompt of
    another session is `foreign`. None for every other acceptance (a delivered or platform prompt of this session, no
    main session here)."""
    known = prompt_id if _UUID_RE.fullmatch(prompt_id) else None
    start = f"COALESCE(s.accepted_at - interval '{TYPED_MARGIN}', '-infinity'::timestamptz)"
    cursor = await conn.execute(
        "SELECT COALESCE(array_agg(DISTINCT w.user_id::text ORDER BY w.user_id::text) FILTER (WHERE w.user_id IS NOT"
        f" NULL AND {writers.ENDED} >= {start}), '{{}}'),"
        " COALESCE(array_agg(DISTINCT w.user_id::text ORDER BY w.user_id::text) FILTER (WHERE w.user_id IS NOT"
        f" NULL AND (w.detached_at >= now() - interval '{PRESENT_SKEW}' OR (w.detached_at IS NULL"
        " AND w.boot = %(boot)s::uuid AND %(live)s)) AND w.attached_at <="
        f" LEAST(%(accepted)s::timestamptz, now()) + interval '{CLOCK_SKEW}'), '{{}}'),"
        " EXISTS (SELECT 1 FROM runner.prompt_event e WHERE e.event_id = %(prompt)s)"
        " OR EXISTS (SELECT 1 FROM runner.prompt_delivery d WHERE d.event_id = %(prompt)s)"
        " OR EXISTS (SELECT 1 FROM runner.platform_prompt p WHERE p.prompt_id = %(prompt)s),"
        " EXISTS (SELECT 1 FROM runner.prompt_delivery d WHERE d.session_id = s.id AND (d.state = 'typed'"
        f" OR (d.state = 'failed' AND d.updated_at >= {start})))"
        " OR EXISTS (SELECT 1 FROM runner.platform_prompt p WHERE p.session_id = s.id AND p.accepted_at IS NULL"
        f" AND COALESCE(p.handed_at, p.created_at) >= {start})"
        " FROM runner.session s LEFT JOIN runner.terminal_writer w ON w.session_id = s.id"
        " WHERE s.id = %(session)s AND s.depth = 0"
        " AND NOT EXISTS (SELECT 1 FROM runner.prompt_delivery d WHERE d.event_id = %(prompt)s AND d.session_id = s.id)"
        " AND NOT EXISTS (SELECT 1 FROM runner.platform_prompt p WHERE p.prompt_id = %(prompt)s"
        " AND p.session_id = s.id) GROUP BY s.id",
        {
            "session": session_id,
            "prompt": known,
            "accepted": accepted,
            "live": session_id in attached.sessions(),
            **writers.params(),
        },
    )
    found = await cursor.fetchone()
    if found is None:
        return None
    return Held(window=list(found[0]), present=list(found[1]), foreign=known is None or found[2], unsettled=found[3])


async def prompt_accepted(
    conn: AsyncConnection[Any],
    session_id: str,
    prompt_id: str,
    *,
    context: Any = None,
    at: object = None,
    keyed: bool = False,
) -> Typed | None:
    """A prompt of the session was accepted: its verified author acts in the turn (module docstring, "Turn"). A prompt
    ID that names no stored prompt being delivered to this session (its delivery row `registered` or `typed`; this
    observer runs before the delivery's, which marks it `accepted`) has no known author - a replayed or forged
    acceptance of an earlier prompt never brings back its author. A continuation the platform wrote for this session
    (`continuation`, not accepted before) acts for the person of the turn it continues (module docstring). Text typed
    into the pane acts for the one person who held a `write` terminal on it in its window, when that person's
    terminal was there at the acceptance and that person still writes in the session's workgroup (`still_acting` with
    `context`; without `context` for nobody), else for nobody (module docstring, "Typed turn"); its `Typed` is
    returned (None for every other prompt); `keyed` is the guest's mark that a write client sent the keys of typed
    text. Every acceptance but one of a prompt the platform wrote, a `foreign` one and a typed turn that names nobody
    while its window had writers moves the start of the next typed turn's window to the earlier of the guest's time of
    the record (`at`) and now: text one of those writers queued may still follow."""
    known = prompt_id if _UUID_RE.fullmatch(prompt_id) else None
    accepted = guest_time(at)
    held = await typed_writers(conn, session_id, prompt_id, accepted)
    typed_actor = None
    # exactly one person in the window, and that person - nobody else - was there at the acceptance
    named = keyed and accepted is not None and held is not None and not held.foreign and not held.unsettled
    if named and held is not None and len(held.window) == 1 and held.window == held.present:
        typed_actor = None if context is None else await still_acting(context, conn, session_id, held.window[0])
    # the window moves only for a turn that is no typed one, one with no writer, or one that named its writer: after a
    # typed turn of nobody a writer's queued text may still follow (Review 1 of #680, pass 6)
    keep = held is not None and (held.foreign or (len(held.window) > 0 and typed_actor is None))
    cursor = await conn.execute(
        "UPDATE runner.session s SET turn_actor = CASE WHEN s.turn_open AND s.turn_actor IS DISTINCT FROM a.author"
        " THEN NULL ELSE a.author END, turn_open = true, accepted_at = CASE WHEN %s OR EXISTS (SELECT 1"
        " FROM runner.platform_prompt q WHERE q.prompt_id = %s AND q.session_id = s.id) THEN s.accepted_at"
        " ELSE LEAST(%s::timestamptz, now()) END FROM (SELECT COALESCE((SELECT e.author_id"
        " FROM runner.prompt_event e JOIN runner.prompt_delivery d ON d.event_id = e.event_id WHERE e.event_id = %s"
        " AND d.session_id = %s AND d.state IN ('registered', 'typed')), (SELECT p.actor_id"
        " FROM runner.platform_prompt p WHERE p.prompt_id = %s AND p.session_id = %s AND p.accepted_at IS NULL),"
        " %s::uuid) AS author) a WHERE s.id = %s RETURNING s.turn_actor::text",
        (
            keep,
            known,
            accepted,
            known,
            session_id,
            known,
            session_id,
            typed_actor,
            session_id,
        ),
    )
    after = await cursor.fetchone()
    await conn.execute(
        "UPDATE runner.platform_prompt SET accepted_at = now() WHERE prompt_id = %s AND session_id = %s"
        " AND accepted_at IS NULL",
        (known, session_id),
    )
    if held is None or after is None:
        return None
    return Typed(actor=after[0], writers=len(held.window))


def typed_turn(*, task_id: str, session_id: str, typed: Typed) -> dict[str, Any]:
    """The outbox audit row `session.typed_turn` of an accepted typed turn: the person it acts for (`triggered_by`,
    null: nobody) and the number of persons who held a `write` terminal in its window (`writers`) - never its text."""
    return {
        "action": TYPED_TURN,
        "result": "ok",
        "task_id": task_id,
        "session_id": session_id,
        "target_kind": "session",
        "target_id": session_id,
        "detail": {"triggered_by": typed.actor, "writers": min(typed.writers, MAX_WRITERS)},
    }


async def continuation(
    conn: AsyncConnection[Any], *, session_id: str, prompt_id: str, actor_id: str | None, cause: str
) -> None:
    """Store a continuation prompt the platform writes for the session's interrupted turn with that turn's acting user
    (module docstring); a repeated hand-over of the same prompt keeps the first row, but a row of the same session the
    guest has not accepted yet takes the person `still_acting` checked for this hand-over: nobody when that person was
    dropped meanwhile, the person again once they write again. The row so never names a person the latest check did
    not keep, and it names the person `session.continued` names. `handed_at` is the latest hand-over: until the guest
    accepts the prompt, a typed turn from then on is nobody's (module docstring, "Typed turn")."""
    if cause not in CAUSES:
        raise ValueError("unknown continuation cause")
    await conn.execute(
        "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, handed_at)"
        " VALUES (%s, %s, %s, %s, now()) ON CONFLICT (prompt_id) DO UPDATE SET actor_id = EXCLUDED.actor_id,"
        " handed_at = now()"
        " WHERE runner.platform_prompt.session_id = EXCLUDED.session_id AND runner.platform_prompt.accepted_at IS NULL",
        (prompt_id, session_id, actor_id, cause),
    )


def continued(*, task_id: str, session_id: str, prompt_id: str, actor_id: str | None, cause: str) -> dict[str, Any]:
    """The outbox audit row `session.continued` of a continuation handed to the guest: the person taken over
    (`triggered_by`: the person `still_acting` kept, null when the interrupted turn had none or that person no longer
    writes in the session's workgroup) and the continuation prompt's ID (`continuation_id`; a
    detail key never names a prompt, `agent_hub.audit.chain` refuses such keys, HOT-41)."""
    return {
        "action": CONTINUED,
        "result": "ok",
        "task_id": task_id,
        "session_id": session_id,
        "target_kind": "session",
        "target_id": session_id,
        "detail": {"cause": cause, "continuation_id": prompt_id, "triggered_by": actor_id},
    }


async def unknown_cause(conn: AsyncConnection[Any], session_id: str) -> str:
    """Why a session's operation had no acting user, for the log (FIX-02): `turn_open=<bool> last_prompt=<author|
    no_author|none>` - whether the turn was still running and whether the session's latest accepted prompt of a person
    had a verified author. A turn that is running while that prompt had an author was started by something else than
    that prompt (a second prompt in the same turn, or a turn without a prompt of a person)."""
    cursor = await conn.execute(
        "SELECT s.turn_open, (SELECT e.author_id IS NOT NULL FROM runner.prompt_delivery d JOIN runner.prompt_event e"
        " ON e.event_id = d.event_id WHERE d.session_id = s.id AND d.state = 'accepted'"
        " ORDER BY d.updated_at DESC, d.scope_seq DESC LIMIT 1) FROM runner.session s WHERE s.id = %s",
        (session_id,),
    )
    found = await cursor.fetchone()
    if found is None:
        return "turn_open=unknown last_prompt=none"
    last = "none" if found[1] is None else "author" if found[1] else "no_author"
    return f"turn_open={'true' if found[0] else 'false'} last_prompt={last}"


async def turn_actor(conn: AsyncConnection[Any], session_id: str) -> str | None:
    """The acting user of the session's turn now (`TURN_ACTOR`; it stays after `idle`), None without one - the person
    a continuation after a model rate limit (`model.retry`, FIX-02) acts for."""
    cursor = await conn.execute(f"SELECT {TURN_ACTOR}::text", (session_id,))
    found = await cursor.fetchone()
    return None if found is None else found[0]


async def still_acting(context: Any, conn: AsyncConnection[Any], session_id: str, person: str | None) -> str | None:
    """`person` while that person may still act in the session's workgroup, else None (module docstring, "Still
    acting"): `wg:write` in the verified log of the session's organization, or a support person of the verified
    platform log while the workgroup is released to support with `write` (ADR-096)."""
    if person is None:
        return None
    cursor = await conn.execute("SELECT org_id::text, wg_id::text FROM runner.session WHERE id = %s", (session_id,))
    found = await cursor.fetchone()
    if found is None:
        return None
    org_id, wg_id = found
    book = book_for(context)
    await book.ensure_loaded(conn)  # a check before the daemon's first load reads the stored copies, never none
    log = book.log(org_id)
    if log is None:
        return None
    state = log.state
    if state.can_write_wg(person, wg_id) or state.support_writes(book.support_roster(), person, wg_id):
        return person
    return None


async def instruction_accepted(conn: AsyncConnection[Any], session_id: str, prompt_id: str) -> None:
    """A child session accepted the prompt of one of its instructions (module docstring, "Turn of a child session")."""
    known = prompt_id if _UUID_RE.fullmatch(prompt_id) else None
    cursor = await conn.execute(
        "SELECT i.actor_id::text, EXISTS (SELECT 1 FROM runner.subagent_instruction j WHERE j.child_session_id ="
        " i.child_session_id AND j.accepted_at IS NOT NULL AND (j.created_at, j.operation_id) > (i.created_at,"
        " i.operation_id)) FROM runner.subagent_instruction i WHERE i.operation_id = %s AND i.child_session_id = %s"
        " AND i.delivered_at IS NOT NULL",
        (known, session_id),
    )
    found = await cursor.fetchone()
    if found is not None and found[1]:
        return  # a replayed acceptance of an earlier instruction never brings back that person's rights
    actor = None if found is None else found[0]
    await conn.execute("UPDATE runner.session SET turn_actor = %s, turn_open = true WHERE id = %s", (actor, session_id))


async def turn_ended(conn: AsyncConnection[Any], session_id: str) -> None:
    await conn.execute("UPDATE runner.session SET turn_open = false WHERE id = %s", (session_id,))


async def stamp(conn: AsyncConnection[Any], session: Session) -> str | None:
    """The acting user of an operation the session requests now (module docstring)."""
    if session.depth > 0:
        cur = await conn.execute(
            "SELECT CASE WHEN s.turn_open OR EXISTS (SELECT 1 FROM runner.subagent_instruction i"
            " WHERE i.child_session_id = s.id AND i.accepted_at IS NOT NULL) THEN s.turn_actor::text"
            " ELSE (SELECT o.actor_id::text FROM runner.operation o WHERE o.child_session_id = s.id"
            " AND o.type = 'subagent.request' AND o.actor_id IS NOT NULL ORDER BY o.created_at, o.id LIMIT 1) END"
            " FROM runner.session s WHERE s.id = %s",
            (session.id,),
        )
    else:
        cur = await conn.execute("SELECT turn_actor::text FROM runner.session WHERE id = %s", (session.id,))
    row = await cur.fetchone()
    return None if row is None else row[0]


async def cached_version(conn: AsyncConnection[Any], operation: Acting, kind: str) -> int | None:
    """The version of the acting user's cached credential of `kind` (None without an acting user or record)."""
    if operation.actor_id is None:
        return None
    found = await cache.cached(conn, operation.actor_id, kind)
    return None if found is None else found[0]


@asynccontextmanager
async def opened(context: Any, operation: Acting, kind: str) -> AsyncIterator[dict[str, Any]]:
    """The acting user's credential body of `kind` for one use (`cache.opened`); never anybody else's."""
    if kind not in PERSONAL_KINDS or needs(operation.type) != kind:
        raise ValueError("not a personal connection of this operation")
    if operation.actor_id is None:
        raise cache.CredentialUnavailable("no_actor")
    async with cache.opened(context, operation.actor_id, kind) as body:
        if kind == "github" and app.is_app(body):
            raise cache.CredentialUnavailable("app_form")  # a person's own record never holds the App form (ADR-681)
        if operator.foreign_copy(context, operation.actor_id, body.get("token")):
            raise cache.CredentialUnavailable("shared")
        yield body


@asynccontextmanager
async def opened_identity(context: Any, operation: Acting, record: Identity) -> AsyncIterator[dict[str, Any]]:
    """The body of a GitHub identity record for one use (module docstring)."""
    if needs(operation.type) != "github":
        raise ValueError("not a personal connection of this operation")
    if operation.actor_id is None:
        raise cache.CredentialUnavailable("no_actor")
    if record.owner_kind == identities.USER and record.owner != operation.actor_id:
        raise cache.CredentialUnavailable("not_actor")
    async with identities.opened(context, record) as body:
        if record.owner_kind == identities.USER and app.is_app(body):
            raise cache.CredentialUnavailable("app_form")  # a person's own record never holds the App form (ADR-681)
        if record.owner_kind == identities.USER and operator.foreign_copy(context, record.owner, body.get("token")):
            raise cache.CredentialUnavailable("shared")
        yield body


async def primary_record_id(conn: AsyncConnection[Any], operation: Acting) -> str | None:
    """The record ID of the acting user's cached primary `github` record."""
    if operation.actor_id is None:
        return None
    return await identities.primary_id(conn, operation.actor_id)


def _account(body: dict[str, Any]) -> tuple[int, str] | None:
    login, account = body.get("login"), body.get("user_id")
    if not isinstance(login, str) or not _LOGIN_RE.fullmatch(login):
        return None
    if not isinstance(account, int) or isinstance(account, bool) or not 1 <= account <= MAX_ACCOUNT_ID:
        return None
    return account, login


async def attribution(context: Any, user: str) -> tuple[int, str] | None:
    """`(account ID, login)` of the person's own primary GitHub record, to name the person (module docstring)."""
    try:
        async with cache.opened(context, user, "github") as body:
            found = _account(body)
            copy = body.get("source") == "operator" or operator.foreign_copy(context, user, body.get("token"))
    except (cache.CredentialUnavailable, HubRefusal):
        return None
    return None if copy else found


async def instructors(conn: AsyncConnection[Any], task_id: str) -> list[str]:
    """The verified authors of the task's delivered prompts stored on this device, newest first, each once."""
    cur = await conn.execute(
        "SELECT e.author_id::text FROM runner.prompt_event e JOIN runner.prompt_delivery d ON d.event_id = e.event_id"
        " WHERE e.task_id = %s AND d.state = ANY(%s) AND e.author_id IS NOT NULL ORDER BY e.scope_seq DESC",
        (task_id, list(DELIVERED)),
    )
    found: list[str] = []
    for (author,) in await cur.fetchall():
        if author not in found:
            found.append(author)
    return found
