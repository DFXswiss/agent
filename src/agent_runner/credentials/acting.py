"""Whose personal connection an operation uses, and who a turn is attributed to (KONZEPT E-72, ADR-636; A15 and E-19,
ADR-070 as amended; 05-runner.md section 12 step 3).

A session's agent acts as the agent of its task (KONZEPT E-72): which operations it may use and with which
connections follows from the task, its workgroup and organization - never from the person whose prompt or typed text
started the turn. A typed turn, a prompt of any writer of the task and a continuation of the platform get the same
access. A personal connection is still one person's own: an operation opens only the **task owner's** records, and the
owner's own GitHub connection only while the owner released it to the session's workgroup (**Release**, below). This
module is the only place that decides it and the only place that opens a personal credential for an operation (a
structural test keeps it so).

The **acting user** of a turn (the person whose prompt or typed text started it) decides nothing any more: it is kept
only for the audit (`triggered_by` of the registration, `stamp`), so every operation names the person it came from.

- **Whose GitHub records** (`identity_user`, `task_owner`): the task owner (`operation.owner_id`, the session's
  `credential_owner`), with or without an acting user. Company records are no personal connection; whether the task
  may use one is decided by `github.identity.usable` with the owner as the human of ADR-078 section 2.
- **Release** (`released`, `opened`, `opened_identity`; KONZEPT E-72 point 1B): the owner's own `github` record opens
  for an operation only while its sealed body names the operation's workgroup in `use.wgs` (the owner sets it with
  `agent-platform credentials release-github`, like the release of a mailbox or a debug sign-in), else
  `CredentialUnavailable("not_released")` (`NOT_RELEASED` names the remedy). The release lives on the owner's primary
  record only and covers every other own record of the owner (`opened_identity`, `github connect --identity`); a
  `use` in a further record counts for nothing, so what `release-github` and the web's checkboxes show and take back
  is the whole release. The token never leaves this device; the
  release decides whether the task's agent may act with it at all. Only a copy of the operator's account stored as
  the owner's record (`source:"operator"`, ADR-053), which is no personal connection of the owner, needs no release;
  the path of a person's own read on their own device (`own_read`) was removed with its last producer, the device's
  pull status (ADR-1316 work package P2).
- **Typed turn** (`prompt_accepted` with `typed_by`; KONZEPT E-72, ADR-636): text typed into a main session's pane is
  attributed to the one person attached to write (`terminal.attached.writer`: the verified requester of a terminal
  connection the hub paired with `write`, `terminal.connect`); nobody when no or several writers are attached. The
  turn is marked typed (`runner.session.turn_typed`, `typed_turn`): it has no verified instruction text, so the switch
  of a working mode, which needs a quote of that text, refuses it (`modes.quote`).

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
  `turn_actor` when the pause is recorded, NULL when that turn had none) and whether that turn was typed
  (`TURN_TYPED`, runner migration `20261210131328_continuation_actor_typed`); before the prompt is handed to the guest,
  `continuation` stores both with the prompt (`runner.platform_prompt`). Its `prompt_accepted` then makes that person
  the acting user, exactly like the prompt of the turn it continues - once (`accepted_at`), only for the session it
  was written for - and the continuation of a typed turn a typed turn again, so the audit keeps its writer while a
  commit never names that guess and a child never gets it (ADR-636 point 5); the sender line stays the platform's
  (`prompts.speaker`). `continued(...)` is its audit row `session.continued`, naming the person taken over
  (`triggered_by`). The continuation after a model rate limit (`model.retry`, FIX-02, cause `retry`), the renewal
  sentence after a refused model access (`model.fallback`, HOT-26, cause `model`; HOT-51 point 7) and the notices of
  the instruction of a merge obligation have no pause row: they take the session's `turn_actor` and its typed flag
  when they are handed over (`continue_turn`; both stay after `idle`), so the audit names the person of the continued
  turn. The moved-target check is no longer the runner's: the hub runs it since ADR-1316 P9b
  (`agent_hub.movedtarget`), and its answer is a hub notice of the kind `moved_target`
  (`agent_runner.notices.delivery`).
  Every prompt the runner writes itself goes through `continuation` (a structural test keeps it so).
- **Still acting** (ADR-070, ADR-089, for the audit since ADR-636): the person a continuation of the platform names
  (the session's `turn_actor`, a pause's recorded person, the chooser of a working mode) is remembered from an earlier
  turn, so it is checked again when it is used: `still_acting` keeps that person only while the verified log of the
  session's organization gives them `wg:write` on the session's workgroup, or they are a support person while the
  workgroup is released to support with `write` (ADR-096); otherwise the continuation is stored without a person. A
  repeated hand-over of a continuation the guest has not accepted yet stores the person of its own check
  (`continuation`). Every caller of `continuation` passes its person through `still_acting` first (a structural test
  keeps it so), in the transaction that stores it, and names the checked person in `session.continued`. The conflict
  watch and the pull-request outcomes act with the task owner's records and ask no person of a turn - only while the
  owner still writes in the workgroup (`writing_owner`, the same check); the moved-target check reads no GitHub on the
  runner since ADR-1316 P9b (the hub runs it, `agent_hub.movedtarget`).
- `stamp(conn, session)`: the acting user at the receipt of an operation request (journal handler) and of a forwarded
  read (ADR-089), for the audit: the turn's acting user of a main session; of a child session (`depth` > 0) the acting
  user of its turn once it accepted an instruction, before that (and for a child older than the instructions) the
  acting user of the `subagent.request` that started it. The stamp is stored with the operation and never changes.
- `cached_version(conn, operation, kind)`: the version of the task owner's cached credential (None without an owner
  or record); `opened(context, operation, kind)`: its decrypted body for one use - `CredentialUnavailable` with
  `no_owner` while the session's owner is unknown, `not_released` without the release, `shared` for a copy of the
  operator's GitHub token held by anybody but the operator's user (`github.operator.foreign_copy`), and `app_form` for
  a `github` body in the App form (ADR-681 section 1: a person's own record never holds a GitHub App, such a record
  does not open for an operation). A body without `token` (the App form of a company record) is never a foreign copy.

GitHub identities (KOR-47, ADR-078): the task owner may hold several own `github` records beside the primary one,
and a task may act with a company record of its organization (`github.identity` decides which one, with the task
owner as the human of ADR-078 section 2). Every opening of a GitHub identity record for an operation goes through here
as well:

- `opened_identity(context, operation, record)`: the body of an identity record (`credentials.identities`) for one
  use. A personal record (`owner_kind` `user`) opens only when its owner is the task owner, it is released to the
  operation's workgroup and it is no foreign copy of the operator's token; a company record (`org`) is no personal
  connection - whether the task may use it is decided by `github.identity.usable` from the verified membership log.
  `CredentialUnavailable` (`no_owner`, `not_owner`, `not_released`, `shared`, `app_form` for a personal record in the
  App form, or the opening's own reason) otherwise.
- `primary_record_id(conn, operation)`: the record ID of the task owner's cached primary record (None without one).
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

Start of a session (ADR-433 section 2): the organization's skill set is read when a session starts or resumes, before
an instruction of the turn is accepted, so there is no acting user and no operation. `opened_for_start(context,
owner_id, org_id, wg_id)` opens the session owner's own `github` body for that read: the session is the owner's, the
read is a GET of exactly the source the organization's admins named for every session of the organization, and its
result is that skill set, the same for every person who writes in the task. As every use of the owner's own
connection for a task (KONZEPT E-72 point 1B, ADR-636), it opens only while the owner still writes in the session's
workgroup (`owner_left`; `not_acting` without a verified log of the organization) and only where the owner released
it to that workgroup (`not_released`); a copy of the operator's account needs neither (`_exempt`). No operation,
`github.*` type or instruction of another person ever reaches this function; a foreign copy of the operator's token
does not open (`shared`).

Approval of a release (ADR-1821 section 7, as amended on 2026-12-28): the person approved the release with their
passkey, and the organization's GitHub App writes the approving review in that person's name, so the person needs no
GitHub account. `opened_for_release(context, person, slug)` opens the App record `slug` of an organization the person is
an active user member of, by the verified log, for the one review of `github.release_review`, whose request the person's
own identity signed and whose passkey approval the caller verified. No task owner and no workgroup decide it, and no
personal record opens there.

Acts of a person on GitHub (`github.person_act`, ADR-3726): `opened_for_approval(context, person)` opens that person's
own `github` body for the one act that person's own identity signed, and for the question whose account it is
(`github.account_check`, ADR-3819), with the signature of the record, which names to the hub the very record GitHub was
asked with. It reads the record anew from the hub, so one the person removed or replaced opens no more. The release to a
workgroup, which lets the agents of a task act with the connection, plays no part. Only an account of the person's own
opens: never the App form (`app_form`), never the operator's account or a copy of its token (`shared`).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol

from psycopg import AsyncConnection

from agent_runner.credentials import cache, identities
from agent_runner.credentials.identities import Identity
from agent_runner.github import app, operator
from agent_runner.orgs.book import book_for, user_member
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal

PERSONAL_KINDS = frozenset({"github"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
MAX_ACCOUNT_ID = 9_007_199_254_740_991
DELIVERED = ("typed", "accepted")
NOT_RELEASED_REASON = "not_released"
"""`CredentialUnavailable.reason` of the task owner's personal record that is not released to the workgroup."""
RELEASE_COMMAND = "agent-platform credentials release-github --wg <workgroup id>"
NOT_RELEASED = (
    "The task owner's own GitHub connection is not released to this workgroup, so the task's agent may not act with"
    " it. The task owner releases it in the web (Settings, GitHub: the workgroups where the agents of your tasks act)"
    f" or with {RELEASE_COMMAND}; until then only a company account enabled for this workgroup or the operator's"
    " account acts (`github.list_identities`)."
)
OWNER_LEFT_REASON = "owner_left"
"""`CredentialUnavailable.reason` of the task owner's own record while the owner no longer writes in the operation's
workgroup (removed from the organization or without write access there, `still_acting`)."""
OWNER_LEFT = (
    "The task owner no longer writes in this workgroup (removed from the organization or without write access), so"
    " the owner's own GitHub account no longer acts for the task. A writer of the workgroup continues the work in a"
    " task of their own. Nothing was sent."
)
NOT_ACTING_REASON = "not_acting"
"""`CredentialUnavailable.reason` while this device holds no verified log of the operation's organization (its copy
not verified yet, the organization stopped, the device decertified): a state of the device, never `owner_left` - the
call fails as for a record the hub refuses (`_owner_writes`)."""
OWNER_UNKNOWN = (
    "The owner of this task is not known on this device, so none of the owner's records may be used (a GitHub"
    " connection, the DFX debug sign-in). Nothing was sent."
)
TURN_ACTOR = "(SELECT s.turn_actor FROM runner.session s WHERE s.id = %s)"
"""SQL of the acting user of a session's turn (parameter: the session ID), recorded with a pause."""
TURN_TYPED = "COALESCE((SELECT s.turn_typed FROM runner.session s WHERE s.id = %s), false)"
"""SQL of whether that turn was typed into the pane (parameter: the session ID), recorded with a pause next to the
acting user, so its continuation keeps the person for the audit and stays a typed turn (`continuation`)."""
CONTINUED = "session.continued"
CAUSES = frozenset({"credit", "model", "retry", "branch", "mode", "wait", "monitor"})
"""The causes of a prompt the runner writes itself: a credit or model pause, a model retry, the conflict watch's notice
(`github.watch`, the branch keeper's until ADR-1316 P9a), the wake of a working mode's driver (`modes.drivers.wake`,
migration `0064_mode_wake`), the wake of a main session for a subagent or an operation it waits for (`pings.wake`,
migration `20261210102738_wait_wake`) and a monitor's notice to the owner's hosted orchestrator (`agent_runner.notices`,
ADR-1316 P4; migration `20261211195312_monitor_cause`, ADR-940 section 7)."""


class Acting(Protocol):
    """What the decision needs of an operation (`operations.records.Operation`): its type and its task's owner; the
    workgroup (`wg_id`) is read where present."""

    @property
    def type(self) -> str: ...

    @property
    def owner_id(self) -> str | None: ...


class Owned(Protocol):
    @property
    def owner_id(self) -> str | None: ...


class OwnedSession(Owned, Protocol):
    @property
    def id(self) -> str: ...

    @property
    def owner_id(self) -> str | None: ...


class Session(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def depth(self) -> int: ...


def needs(op_type: str) -> str | None:
    """The personal credential kind an operation type uses (None: none)."""
    return "github" if op_type.startswith("github.") else None


SENT_ITEMS = 20
"""The entries `platform_prompt.notice_attempts` keeps at most (`sent_with`): beyond it the earliest ones and the newest
one stay exact, and those between them share one entry."""


def sent_with(
    sent: Sequence[Mapping[str, Any]] | None, attempt: str | None, covers: Sequence[str]
) -> list[dict[str, Any]]:
    """`platform_prompt.notice_attempts` with the registration `attempt` that names `covers`, about to be sent
    (`notices.delivery._keeping`): one entry for all registrations in a row that name the same. Without an `attempt` (an
    older guest, which never names one) nothing is added.

    No entry is dropped, since the guest may have taken any of them: each answer was lost, and a registration the guest
    refused is taken out with its refusal (`notices.delivery._BACK`). Beyond `SENT_ITEMS` the two entries before the
    newest become one that names only what both name, so an item the session may not have got is handed again rather
    than lost. The earliest ones stay exact: the guest keeps the text it took first."""
    found = [dict(entry) for entry in sent or ()]
    if attempt is not None and found and found[-1]["covers"] == list(covers):
        found[-1]["last"] = attempt
    elif attempt is not None:
        found.append({"first": attempt, "last": attempt, "covers": list(covers)})
    if len(found) > SENT_ITEMS:
        older, newer = found[-3:-1]
        both = [item for item in older["covers"] if item in newer["covers"]]
        found[-3:-1] = [{"first": older["first"], "last": newer["last"], "covers": both}]
    return found


def named_by(sent: Sequence[Mapping[str, Any]] | None, attempt: str) -> list[str] | None:
    """What the registration `attempt` named, by `platform_prompt.notice_attempts`; of one in an entry that stands for
    several lists (`sent_with`) only what all of them named. None for an attempt in no entry's range: one sent before
    the list was kept, one the guest refused, or one an older runner sent before or after the entries. The attempts
    ascend (`notices.delivery._attempt`), and the text of a UUIDv7 has the order of its time."""
    for entry in sent or ():
        if entry["first"] <= attempt.lower() <= entry["last"]:
            return [str(item) for item in entry["covers"]]
    return None


async def prompt_accepted(
    conn: AsyncConnection[Any],
    session_id: str,
    prompt_id: str,
    *,
    typed_by: str | None = None,
    attempt: str | None = None,
) -> None:
    """A prompt of the session was accepted: the turn is attributed to its verified author (module docstring, "Turn").
    A prompt ID that names no stored prompt being delivered to this session (its delivery row `registered` or `typed`;
    this observer runs before the delivery's, which marks it `accepted`) has no known author - a replayed or forged
    acceptance of an earlier prompt never brings back its author. A continuation the platform wrote for this session
    (`continuation`, not accepted before) is attributed to the person of the turn it continues (module docstring), and
    the continuation of a typed turn is a typed turn again (`platform_prompt.actor_typed`). A turn of text typed into
    the pane - a prompt ID that names neither a delivery nor a continuation of this session, the `typed_prompt` of
    `sessions.journal.turn_reason` - is attributed to `typed_by`, the one person attached to write
    (`terminal.attached.writer`; module docstring, "Typed turn"), and marks the turn typed (`turn_typed`, migration
    `20261210131326_session_turn_typed`) until the next turn: such a turn has no verified text of an instruction.
    `attempt`: the registration the guest accepted, where its record names it. A prompt that keeps what each of its
    registrations named (`notice_attempts`) then holds what that one named (`named_by`), also when its answer was lost
    (#5547); without it, or without an entry for it, `notice_covers` stays what every registration named."""
    known = prompt_id if _UUID_RE.fullmatch(prompt_id) else None
    await conn.execute(
        "UPDATE runner.session s SET turn_actor = CASE WHEN s.turn_open AND s.turn_actor IS DISTINCT FROM a.author"
        " THEN NULL ELSE a.author END, turn_typed = (s.turn_open AND s.turn_typed) OR a.typed, turn_open = true"
        " FROM (SELECT t.typed OR COALESCE(t.continued_typed, false) AS typed, COALESCE((SELECT e.author_id"
        " FROM runner.prompt_event e JOIN runner.prompt_delivery d ON d.event_id = e.event_id WHERE e.event_id = %s"
        " AND d.session_id = %s AND d.state IN ('registered', 'typed')), (SELECT p.actor_id"
        " FROM runner.platform_prompt p WHERE p.prompt_id = %s AND p.session_id = %s AND p.accepted_at IS NULL),"
        " CASE WHEN t.typed THEN %s::uuid END)"
        " AS author FROM (SELECT NOT EXISTS (SELECT 1 FROM runner.prompt_delivery d WHERE d.event_id = %s"
        " AND d.session_id = %s) AND NOT EXISTS (SELECT 1 FROM runner.platform_prompt p WHERE p.prompt_id = %s"
        " AND p.session_id = %s) AS typed, (SELECT p.actor_typed FROM runner.platform_prompt p WHERE p.prompt_id = %s"
        " AND p.session_id = %s AND p.accepted_at IS NULL) AS continued_typed) t) a WHERE s.id = %s",
        (
            known,
            session_id,
            known,
            session_id,
            typed_by,
            known,
            session_id,
            known,
            session_id,
            known,
            session_id,
            session_id,
        ),
    )
    marked = await conn.execute(
        "UPDATE runner.platform_prompt SET accepted_at = now() WHERE prompt_id = %s AND session_id = %s"
        " AND accepted_at IS NULL RETURNING notice_attempts",
        (known, session_id),
    )
    row = await marked.fetchone()
    covers = None if row is None or attempt is None else named_by(row[0], attempt)
    if covers is not None:
        await conn.execute(_MATCHED, (covers, known, session_id))


_MATCHED = (
    "UPDATE runner.platform_prompt SET notice_covers = %s::uuid[], notice_attempts = NULL"
    " WHERE prompt_id = %s AND session_id = %s"
)
"""The accepted prompt holds exactly these items (`prompt_accepted`; the primary key). Without `notice_attempts` an
accepted prompt keeps them, whatever the guest answers to a registration still under way
(`notices.delivery._BACK`)."""


@dataclass
class Retry:
    """A prompt registered once more whose answer the runner has not stored yet (`RETRIES`): the session it is for,
    `bound`, the attempt bound before this registration, and `refused`, the versions of the prompt's row that the
    guest's refusals of that one wrote meanwhile (`_REFUSED_BEFORE`)."""

    session_id: str
    bound: str | None
    refused: set[str] = field(default_factory=set)


RETRIES: dict[str, Retry] = {}
"""The registrations under way by the prompt ID (`notices.delivery._keeping`), at most one per prompt: the hand-over
runs under its session's lock. Each ends with its hand-over, also one without an answer (`notices.delivery.hand`), or
once the guest's refusal of the registration is stored, when that failed at first (`notices.delivery._store_answers`).
While one is under way its own attempt is bound, so the refusal of the attempt before it marks no row
(`prompt_refused`) and is kept here: a guest that does not take the registration had refused the only text it held.
Where no attempt was bound, that is not proven and may not count (`notices.delivery.HOLDS`).
Written and read under the lock of the prompt's row, so neither side misses the other. The transaction or the savepoint
of a refusal can still be rolled back after that, so the refusal writes the row and counts only while the row has the
version it wrote: a rollback brings the version before back, and a refusal read again writes one of its own."""
_REFUSED_BEFORE = (
    "UPDATE runner.platform_prompt SET refused_at = refused_at WHERE prompt_id = %s AND session_id = %s"
    " AND accepted_at IS NULL RETURNING xmin::text"
)
"""The refusal of the attempt bound before (`RETRIES`): it changes no value and answers the version it gave the row (the
primary key)."""


async def prompt_refused(
    conn: AsyncConnection[Any], session_id: str, prompt_id: str, attempt: str | None = None
) -> None:
    """The guest refused a prompt of the session (`session.state prompt_refused`, any reason): a prompt the runner wrote
    for it and not accepted is marked refused (`runner.platform_prompt.refused_at`, migration
    `20261223213040_platform_prompt_refused`), so the hand-over of an early stop's continuation is settled `held`
    (`agent_runner.notices.delivery.settled`, #2335). `attempt`: the identity of the registration the guest refused
    (guest change `WORK-THROUGH-HANDOVER`); while the continuation is bound with another one
    (`platform_prompt.notice_attempt`), the refusal is of an earlier attempt and marks nothing, so it never settles a
    registration the guest created anew after it (Review 2 of #2335 at 25f020d, finding 3). A refusal that names none
    marks a continuation as before, and so does any refusal of a prompt bound with none. A prompt with jobs of the
    coordinator (no notice bound) that is bound with an attempt is marked only by a refusal that names it: of a guest
    that names none nothing tells which registration it refused, and a job released by the refusal of an earlier one
    would be done twice (`notices.delivery._keeping`, #4786). While such a prompt is registered once more, the refusal
    of the attempt bound before is kept until the guest answered (`RETRIES`, #5236), only one of the session the prompt
    is for, as for the row: without a row of this session nothing is kept. An ID that is no UUID names no such prompt or
    attempt."""
    if not _UUID_RE.fullmatch(prompt_id) or (attempt is not None and not _UUID_RE.fullmatch(attempt)):
        return
    # locked first: an update that matches no row waits for nobody, and the answer to a retry may be stored right now
    locked = await conn.execute(
        "SELECT 1 FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s FOR UPDATE",
        (prompt_id, session_id),
    )
    if await locked.fetchone() is None:
        return  # no prompt of this session
    marked = await conn.execute(
        "UPDATE runner.platform_prompt SET refused_at = now() WHERE prompt_id = %s AND session_id = %s"
        " AND accepted_at IS NULL AND (notice_attempt IS NULL OR notice_attempt = %s::uuid"
        " OR (%s::uuid IS NULL AND notice_id IS NOT NULL))",
        (prompt_id, session_id, attempt, attempt),
    )
    retry = RETRIES.get(prompt_id.lower())
    if marked.rowcount != 0 or retry is None or retry.session_id != session_id:
        return
    # the condition of the statement above, for the attempt that was bound before the retry
    if retry.bound is None or (attempt is not None and attempt.lower() == retry.bound):
        written = await (await conn.execute(_REFUSED_BEFORE, (prompt_id, session_id))).fetchone()
        if written is not None:
            retry.refused.add(written[0])


async def continuation(
    conn: AsyncConnection[Any],
    *,
    session_id: str,
    prompt_id: str,
    actor_id: str | None,
    cause: str,
    actor_typed: bool = False,
    holds_jobs: bool = False,
) -> None:
    """Store a continuation prompt the platform writes for the session's interrupted turn with that turn's acting user
    (module docstring); a repeated hand-over of the same prompt keeps the first row, but a row of the same session the
    guest has not accepted yet takes the person `still_acting` checked for this hand-over: nobody when that person was
    dropped meanwhile, the person again once they write again. A new hand-over loses a refusal of an earlier one
    (`prompt_refused`); a registration again of a continuation still bound to its notice (`notices.delivery.again`) is
    no new hand-over and keeps it, decided in this statement (Review 2 of #2335 at 80407f6, finding 6), and so does a
    prompt that keeps its jobs, whose refusal goes with the registration itself (`notices.delivery._SEND`). The row
    so never names a person the latest check did not keep, and it names the person `session.continued` names.
    `actor_typed`: the continued turn was typed into the pane (`TURN_TYPED`), so its person is the attached writer,
    kept for the audit, and the continuation is a typed turn again (`prompt_accepted`): never named as a co-author,
    never passed on (ADR-636 point 5). `holds_jobs`: the prompt keeps the list of the jobs it holds
    (`notices.delivery._keeping`); a new row begins with an empty one, so a row without a list is one an older runner
    stored, which may have registered it."""
    if cause not in CAUSES:
        raise ValueError("unknown continuation cause")
    await conn.execute(
        "INSERT INTO runner.platform_prompt (prompt_id, session_id, actor_id, cause, actor_typed, notice_covers)"
        " VALUES (%s, %s, %s, %s, %s, %s::uuid[]) ON CONFLICT (prompt_id) DO UPDATE SET actor_id = EXCLUDED.actor_id,"
        " actor_typed = EXCLUDED.actor_typed, refused_at = CASE"
        " WHEN runner.platform_prompt.notice_id IS NULL AND NOT %s THEN NULL ELSE runner.platform_prompt.refused_at END"
        " WHERE runner.platform_prompt.session_id = EXCLUDED.session_id AND runner.platform_prompt.accepted_at IS NULL",
        (
            prompt_id,
            session_id,
            actor_id,
            cause,
            actor_typed and actor_id is not None,
            [] if holds_jobs else None,
            holds_jobs,
        ),
    )


async def continue_turn(
    context: Any, conn: AsyncConnection[Any], *, session_id: str, prompt_id: str, cause: str
) -> str | None:
    """Store a continuation of the session's current turn (`continuation`): its acting user while that person still
    acts in the workgroup (`still_acting`) and whether the turn was typed (`typed_turn`); the person stored, for
    `continued`."""
    actor = await still_acting(context, conn, session_id, await turn_actor(conn, session_id))
    typed = await typed_turn(conn, session_id)
    await continuation(conn, session_id=session_id, prompt_id=prompt_id, actor_id=actor, cause=cause, actor_typed=typed)
    return actor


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


async def typed_turn(conn: AsyncConnection[Any], session_id: str) -> bool:
    """Whether the session's current turn holds text typed into its pane (module docstring, "Typed turn")."""
    cursor = await conn.execute("SELECT turn_typed FROM runner.session WHERE id = %s", (session_id,))
    found = await cursor.fetchone()
    return found is not None and bool(found[0])


async def turn_actor(conn: AsyncConnection[Any], session_id: str) -> str | None:
    """The acting user of the session's turn now (`TURN_ACTOR`; it stays after `idle`), None without one - the person
    the audit names for a continuation after a model rate limit (`model.retry`, FIX-02); for a typed turn its attached
    writer, whose continuation is stored with `actor_typed` (`typed_turn`)."""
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
    return person if await _writes(context, conn, org_id, wg_id, person) else None


async def _writes(context: Any, conn: AsyncConnection[Any], org_id: str, wg_id: str, person: str) -> bool:
    """The person may write in the workgroup by the verified logs (`still_acting`)."""
    book = book_for(context)
    await book.ensure_loaded(conn)  # a check before the daemon's first load reads the stored copies, never none
    log = book.log(org_id)
    if log is None:
        return False
    state = log.state
    return bool(state.can_write_wg(person, wg_id) or state.support_writes(book.support_roster(), person, wg_id))


async def _owner_writes(context: Any, operation: Acting) -> bool:
    """The task owner still writes in the operation's workgroup (`still_acting`): an own record of an owner who was
    removed or lost write access never acts for the task (ADR-636). Without a verified log of the organization on this
    device nothing tells whether the owner left: `NOT_ACTING_REASON`, never False. A stand-in without its organization
    - the background reads' (`github.stand_in`), which open the owner only after `writing_owner` - is checked by its
    caller."""
    org_id, wg_id, owner = getattr(operation, "org_id", None), getattr(operation, "wg_id", None), operation.owner_id
    if not isinstance(org_id, str) or not isinstance(wg_id, str) or owner is None:
        return True
    return await _owner_writes_in(context, org_id, wg_id, owner)


async def _owner_writes_in(context: Any, org_id: str, wg_id: str, owner: str) -> bool:
    """The owner writes in the workgroup by the verified logs (`_owner_writes`, `opened_for_start`);
    `NOT_ACTING_REASON` without a verified log of the organization on this device."""
    async with store_session(context.pool) as conn:
        book = book_for(context)
        await book.ensure_loaded(conn)
        if book.log(org_id) is None:
            raise cache.CredentialUnavailable(NOT_ACTING_REASON)
        return await _writes(context, conn, org_id, wg_id, owner)


async def writing_owner(context: Any, conn: AsyncConnection[Any], session: OwnedSession) -> str | None:
    """The task owner while the owner still writes in the session's workgroup (`still_acting`), else None: the person
    whose records the background GitHub work of a task (conflict watch, pull-request outcomes) may open - a removed
    owner's token never acts for the task any more (ADR-636). The moved-target check is the hub's since ADR-1316 P9b
    (`agent_hub.movedtarget`)."""
    return await still_acting(context, conn, session.id, task_owner(session))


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
            " AND o.type = 'subagent.request' AND o.actor_id IS NOT NULL AND NOT o.actor_typed"
            " ORDER BY o.created_at, o.id LIMIT 1) END"
            " FROM runner.session s WHERE s.id = %s",
            (session.id,),
        )
    else:
        cur = await conn.execute("SELECT turn_actor::text FROM runner.session WHERE id = %s", (session.id,))
    row = await cur.fetchone()
    return None if row is None else row[0]


def task_owner(session: Owned) -> str | None:
    """The owner of the session's task (`runner.session.credential_owner`), the person whose released GitHub records a
    stand-in operation of that task may open (module docstring, "Whose GitHub records"); None while unknown."""
    return session.owner_id


def identity_user(operation: Acting) -> str | None:
    """The person whose GitHub records the operation may open: the task owner (module docstring); None while unknown.
    The acting user of the turn plays no part (KONZEPT E-72)."""
    return operation.owner_id


def released(body: Mapping[str, Any], wg_id: object) -> bool:
    """The record body's sealed release `use.wgs` names the workgroup (module docstring, "Release")."""
    use = body.get("use")
    wgs = use.get("wgs") if isinstance(use, dict) else None
    return isinstance(wg_id, str) and isinstance(wgs, list) and wg_id in wgs


def _exempt(body: Mapping[str, Any]) -> bool:
    """A copy of the operator's account (`source:"operator"`, ADR-053: no personal connection of the owner) needs
    neither the owner's release nor the owner's write access."""
    return body.get("source") == "operator"


async def _check_release(context: Any, operation: Acting, body: Mapping[str, Any]) -> None:
    """`owner_left` while the owner no longer writes in the operation's workgroup (`_owner_writes`), `not_released`
    unless the body is released to it - neither for an exempt body (`_exempt`)."""
    if _exempt(body):
        return
    if not await _owner_writes(context, operation):
        raise cache.CredentialUnavailable(OWNER_LEFT_REASON)
    if not released(body, getattr(operation, "wg_id", None)):
        raise cache.CredentialUnavailable(NOT_RELEASED_REASON)


async def _primary_released(context: Any, operation: Acting, owner: str) -> bool:
    """The owner's primary `github` record is released to the operation's workgroup: the owner's release covers every
    own record of the owner (module docstring, "Release"); False without a primary record (`missing`: no release was
    ever given). Every other reason it does not open - the hub refuses or cannot be reached, this device holds no key
    for it, it does not verify - is no missing release and fails the call as it does for the primary record itself
    (`opened`), so the remedy "release it" is never given for a state of the hub or the device."""
    try:
        async with cache.opened(context, owner, "github") as primary:
            return released(primary, getattr(operation, "wg_id", None))
    except cache.CredentialUnavailable as unavailable:
        if unavailable.reason == "missing":
            return False
        raise


async def cached_version(conn: AsyncConnection[Any], operation: Acting, kind: str) -> int | None:
    """The version of the task owner's cached credential of `kind` (None without an owner or record)."""
    user = identity_user(operation)
    if user is None:
        return None
    found = await cache.cached(conn, user, kind)
    return None if found is None else found[0]


@asynccontextmanager
async def opened(context: Any, operation: Acting, kind: str) -> AsyncIterator[dict[str, Any]]:
    """The task owner's credential body of `kind` for one use (`cache.opened`), only while it is released to the
    operation's workgroup; never anybody else's."""
    if kind not in PERSONAL_KINDS or needs(operation.type) != kind:
        raise ValueError("not a personal connection of this operation")
    user = identity_user(operation)
    if user is None:
        raise cache.CredentialUnavailable("no_owner")
    async with cache.opened(context, user, kind) as body:
        if kind == "github" and app.is_app(body):
            raise cache.CredentialUnavailable("app_form")  # a person's own record never holds the App form (ADR-681)
        if operator.foreign_copy(context, user, body.get("token")):
            raise cache.CredentialUnavailable("shared")
        await _check_release(context, operation, body)
        yield body


@asynccontextmanager
async def opened_identity(context: Any, operation: Acting, record: Identity) -> AsyncIterator[dict[str, Any]]:
    """The body of a GitHub identity record for one use (module docstring)."""
    if needs(operation.type) != "github":
        raise ValueError("not a personal connection of this operation")
    user = identity_user(operation)
    if user is None:
        raise cache.CredentialUnavailable("no_owner")
    if record.owner_kind == identities.USER and record.owner != user:
        raise cache.CredentialUnavailable("not_owner")
    async with identities.opened(context, record) as body:
        if record.owner_kind == identities.USER:
            if app.is_app(body):  # a person's own record never holds the App form (ADR-681)
                raise cache.CredentialUnavailable("app_form")
            if operator.foreign_copy(context, record.owner, body.get("token")):
                raise cache.CredentialUnavailable("shared")
            if not _exempt(body):
                if not await _owner_writes(context, operation):
                    raise cache.CredentialUnavailable(OWNER_LEFT_REASON)
                if not await _primary_released(context, operation, record.owner):
                    raise cache.CredentialUnavailable(NOT_RELEASED_REASON)
        yield body


@asynccontextmanager
async def opened_for_start(context: Any, owner_id: str, org_id: str, wg_id: str) -> AsyncIterator[dict[str, Any]]:
    """The session owner's own `github` body for the start's read of the organization's skills in the session's
    workgroup, only while the owner writes there and released it to it (module docstring)."""
    async with cache.opened(context, owner_id, "github") as body:
        if operator.foreign_copy(context, owner_id, body.get("token")):
            raise cache.CredentialUnavailable("shared")
        if body.get("source") != "operator":
            if not await _owner_writes_in(context, org_id, wg_id, owner_id):
                raise cache.CredentialUnavailable(OWNER_LEFT_REASON)
            if not released(body, wg_id):
                raise cache.CredentialUnavailable(NOT_RELEASED_REASON)
        yield body


@asynccontextmanager
async def opened_for_approval(context: Any, person: str) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """The signature and the body of the `github` record of the person who acts on GitHub themselves (module
    docstring)."""
    async with cache.opened_present(context, person, "github") as (record, body):
        if app.is_app(body):
            raise cache.CredentialUnavailable("app_form")
        if _exempt(body) or operator.foreign_copy(context, person, body.get("token")):
            raise cache.CredentialUnavailable("shared")
        yield str(record["sig"]), body


async def _app_records(context: Any, person: str) -> list[Identity]:
    """The company `github` records of the organizations `person` is an active user member of, by the verified logs."""
    book = book_for(context)
    async with store_session(context.pool) as conn:
        await book.ensure_loaded(conn)
    orgs = [org for org in book.acting_orgs() if user_member(book, org, person)]
    return [
        record for org in orgs for record in await identities.known(context, org) if record.owner_kind == identities.ORG
    ]


@asynccontextmanager
async def opened_for_release(context: Any, person: str, slug: str) -> AsyncIterator[app.App]:
    """The GitHub App `slug` of an organization of the person who approved a release (module docstring).
    `CredentialUnavailable` with the reason a record did not open for, else `missing`."""
    reason = "missing"
    for record in await _app_records(context, person):
        try:
            async with identities.opened(context, record) as body:
                found = app.app_of(body)
        except cache.CredentialUnavailable as unavailable:
            reason = unavailable.reason
            continue
        if found is not None and found.slug == slug:
            yield found
            return
    raise cache.CredentialUnavailable(reason)


async def org_for_release(context: Any, person: str, slug: str) -> str:
    """The organization whose App record `slug` opens for the review of a release `person` approved: the one
    `opened_for_release` writes with. The executor names it itself, from the records it holds, when it judges the act
    of an agent by the verified log of that organization (ADR-4880 section 7); `CredentialUnavailable` as there."""
    reason = "missing"
    for record in await _app_records(context, person):
        try:
            async with identities.opened(context, record) as body:
                found = app.app_of(body)
        except cache.CredentialUnavailable as unavailable:
            reason = unavailable.reason
            continue
        if found is not None and found.slug == slug:
            return record.owner
    raise cache.CredentialUnavailable(reason)


async def primary_record_id(conn: AsyncConnection[Any], operation: Acting) -> str | None:
    """The record ID of the task owner's cached primary `github` record."""
    user = identity_user(operation)
    if user is None:
        return None
    return await identities.primary_id(conn, user)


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
