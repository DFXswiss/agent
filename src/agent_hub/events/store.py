"""Checking and storing events (03-api.md section 4.4, 04-crypto.md sections 4.3, 5.12, 6.4; 02-data-model.md 2.3).

`append_events(connection, events, author, ...)` is the one way into `hub.event` for every hub area: `POST /v1/events`,
the events of a genesis and of a membership-log batch (orgs), `POST /v1/tasks` (tasks), the device outbox (outbox,
with `origin_seqs`) and operation parameters (operations). It runs inside the caller's transaction and is all or
nothing: every event is checked before the first one is stored, and the caller's rollback removes everything.

Per event, in order (the first failing check gives the code, 03-api.md section 11):

1. the object and header format (E1/E2, `agent_hub.crypto.event.check_header`);
2. the header's `author` is the appending principal (`403 forbidden`: nobody submits events signed by somebody else);
3. `notify` only on `whiteboard.entry` (`400 request_invalid`);
4. E9 by `id`: an event with a known `id` (stored, or earlier in the same call) is an idempotent success
   (`replayed`) with byte-identical content and `409 event_conflict` otherwise; a replay is not checked again, so
   an outbox retry after a rotation or a membership change still gets its original result;
5. the org of the header exists (`404 not_found`) and its stored log verifies (`503 unavailable`); the org row is
   held `FOR KEY SHARE`, so a concurrent membership append (which holds it `FOR UPDATE`) cannot change the rights
   between the check and the commit;
6. E1-E8 against the hub's verified log (`agent_hub.log.events.check_event_hub`): `lh` within the log, author an
   active principal at `lh` and not a decertified platform device, E3 kind/scope/author matrix and header rules, E8
   size, E4 signature, E5 right at `lh` **and** at receipt, E6 current epoch or the previous one within 600 s after
   the rotation (receipt time of the newest `scope_epoch` row; never for removed authors), E7 the session of a session
   kind runs on the author device (`hub.session`, rows of the tasks area: same session, task and workgroup); the text
   log of a local session by its starter (KONZEPT E-47, removed by ADR-484) is no longer taken: the hub names no
   starter, so E7 refuses it (`author_not_writer`) and its stored events stay readable. A `ci.check` event needs the
   binding of its run to the author device and task (`ci_run_binding`, ADR-691; `author_not_writer`). A person
   of the support roster of the verified platform log (ADR-096) may author the support kinds of a workgroup released
   with `write`; its event is stored with author kind `user` and audited as `support.write`;
6a. a `session.tool` or `session.file` event carries the header `ref` `CONTENT_FREE_REF` (`409 client_outdated`
   otherwise, `content_free`). The owner's decision of 2026-12-12: the hub stores no copy of code or of file contents,
   in no form, also not encrypted. The hub cannot read a sealed body (ADR-003), so it cannot strip one; the runner
   reduces the body to metadata before it seals it (`agent_guest.contentfree`, applied by
   `agent_runner.sessions.journal`) and states so with this `ref`, which the signature and the AAD cover. An event of
   an older runner, which still carries file contents, is refused: in the outbox that one item is `rejected` and the
   session goes on. Readers do not check the `ref` of these kinds, so the events stored before stay readable;
6b. a `settings.workgroup` event an agent signed carries in the header `ref` the digest of its merge constraints
   (`CONSTRAINTS_REF_RE`: `mc1:` and 64 hex digits; `409 client_outdated` otherwise, `constraints_named`). The hub
   keeps the merge constraints of such an event only for a publication with that digest (ADR-1316 D-7,
   `agent_hub.mergepolicy.constraints`), so an event without one could never have constraints kept: it is not stored,
   the settings event selected before stays selected, its kept constraints stay current and the workgroup's merges go
   on. The agent's tool is updated and the settings are saved again. A person's own event is taken with or without
   the digest. Only a new event is checked: a replay (check 4) and every event stored before stay as they are, and
   what writes `hub.event` without this function (a restore) checks nothing;
7. a task-bound kind (`TASK_KINDS`: `prompt`, `task.meta`, `task.fields`, `task.agent_name`, `task.worklog`,
   `task.todo`) names a task of the event's workgroup: the stored task's workgroup, or for a task the caller creates in
   the same transaction (`created_tasks`) the workgroup it creates it in, is the header's `scope_id`, and no stored
   event of another scope names a task that is not stored yet (`400 header_invalid` otherwise); such a creation holds
   `TASK_CREATE_LOCK` of the task ID;
8. a new event of `agent_hub.release.review_runs.WORDS` (`prompt`, `whiteboard.entry`, `whiteboard.edit`, `task.todo`)
   names no running review of a release (`review_runs.require_none`, `409 conflict` with the reason
   `release_review_running`): whoever writes it, by whichever way.

What these checks read is read for every event of the call at once, not per event (ADR-1191): the stored events with
the call's IDs (E9, one read, `_known`), the platform state (once per call, `_Logs`), and the sessions of its session
events and the current epochs of its scopes (E7 and E6, one read each, `_Facts`), each by its primary key. These reads
and the lock of the org rows go out in one pipeline (`_ask`), in this order: the stored events, the org rows (sorted),
the sessions, the epochs with the head of the platform log. The server runs one after the other, each with a snapshot of
its own (READ COMMITTED), so what follows the org rows is read once they are held, as when each was sent after the
answer before it; the call waits once for all of them instead of once for each.

Then storage: the org rows of the call are held `FOR KEY SHARE` in sorted order, and the row of every new event - its
extracted columns of 02-data-model.md section 2.3, its decoded bytes and its audit row - is built (`_prepare`) before
the first scope head is locked, so that under the locks only statements run (ADR-1191). Then the audit lock, when an
event of the call gets an audit row, and the locks of the runs of its `ci.check` events are taken. The `scope_head` rows
of its scopes are created if missing, locked in sorted order and raised by the number of the call's events of each
scope, in one statement for all scopes (`TAKE_HEADS`; no deadlock between two calls that touch the same
scopes); E9 is repeated
under that lock for every event in one read (a concurrent identical submission that committed meanwhile is a replay,
not a unique violation, and the seqs taken for it are given back at once, `GIVE_BACK`); the binding of every new
`ci.check` is checked again, also against the earlier new `ci.check` events of the same call,
which are not stored yet (`_check_locked`); the new events of each scope
take the next `scope_seq`s in their order (gapless per scope: a rollback undoes the increment), and their rows are
inserted in one statement (`_write`); each event is notified on `agent_hub.events.notify.CHANNEL` when the transaction
is committed, by the live bus of the process or, without one, by that statement. Then the audit row `event.append`
(metadata only; not for the kinds of `agent_hub.audit.eventbatch.BATCHED_KINDS`, which the audit job summarises; the
rows of every event of the call appended at once after the last event, `append_audits`: one lock, one head read and
one insert, in the order of the events, ADR-1191). Last, the registered post-processors run in the same transaction
(`agent_hub.events.hooks`). After the commit the caller passes the result to `agent_hub.events.notify.announce` (live
frames, device hints and the internal signal `event.appended`).

Lock order: org rows, the creation lock of check 7 (only for the one task a caller creates), the global audit lock
(only when an event of the call gets an audit row, or the caller audits in the same transaction), the runs of
`ci.check` events (`_lock_runs`, sorted; their binding is checked again under it), then the scope heads. **No
transaction waits for the audit lock while it holds a scope head**: the audit lock is one for the whole hub and held by
every writer of the audit chain until its commit, so a head held behind it made every append of its scope wait for the
writers of all other scopes (measured in production: 5,564 ms). A caller whose events are all of `BATCHED_KINDS` and
that audits later in the same transaction says so (`audits`).

Two callers take the halves apart, checks first (`check_events`: the org rows only) and the heads later, with the
events in one statement (`send_events`, which waits for the audit lock before the heads when an event gets an audit row
of its own): a device outbox push, whose items run in between (`agent_hub.outbox.process`, rule 2a; ADR-1191), and the
registration of an operation, which stores its `operation.params` event as its last statement
(`agent_hub.operations.register`) and looks for a replay again once it holds the audit lock (`recheck_events`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audits, wait_audit_lock
from agent_hub.audit.eventbatch import BATCHED_KINDS
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto import event as event_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, parse_time, require_keys
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import ERROR_STATUSES, HubError
from agent_hub.events import hooks
from agent_hub.events import notify as event_notify
from agent_hub.log.events import (
    DEVICE_ASSIGNED_WG_SESSION,
    KIND_RULES,
    NOTIFY_ALLOWED,
    SUPPORT_KINDS,
    check_event_hub,
    check_replay,
)
from agent_hub.log.platform import PlatformState
from agent_hub.log.state import AGENT, DEVICE, USER
from agent_hub.log.verify import VerifiedLog
from agent_hub.orgs import logs
from agent_hub.release import review_runs
from agent_hub.support import store as support

Connection = psycopg.Connection[Any]
WG_SCOPE = "wg"
EVENT_KEYS = frozenset({"header", "ct", "sig"})
SESSION_KINDS = frozenset(rule.kind for rule in KIND_RULES if rule.right == DEVICE_ASSIGNED_WG_SESSION)
"""The device-authored session kinds (right `device_assigned_wg_session`, E7)."""
TASK_KINDS = frozenset(
    rule.kind for rule in KIND_RULES if rule.header.get("task") == "set" and rule.header.get("session") == "empty"
)
"""The task-bound kinds of a workgroup without a session (`prompt`, `task.meta`, `task.fields`, `task.agent_name`,
`task.worklog`, `task.todo`): their `task` names a task of the event's workgroup (module docstring, check 7)."""
TASK_CREATE_LOCK = 742180202
"""The first key of the two-key advisory lock of check 7 for a task the call creates (the second is a hash of the task
ID): two creations of one ID - a task and a refused `person.request` - see each other's committed rows."""
CONTENT_FREE_KINDS = frozenset({"session.tool", "session.file"})
CONTENT_FREE_REF = "content-free:1"
"""The header `ref` of a `session.tool` or `session.file` event whose body its runner reduced to metadata (check 6a;
`agent_guest.contentfree.MARK`, the same text)."""
SETTINGS_KIND = "settings.workgroup"
CONSTRAINTS_REF_RE = re.compile(r"mc1:[0-9a-f]{64}")
"""The header `ref` of a `settings.workgroup` event that names the digest of its merge constraints (check 6b; built by
`agent_hub.mergepolicy.constraints.reference`, which the publication is compared with)."""
CRYPTO_FALLBACK = {"log_fork": "header_invalid"}
"""Reader-only codes and their hub form (an `lh` beyond the hub's head is a malformed header at the hub)."""


@dataclass(frozen=True)
class StoredEvent:
    """One event of an `append_events` call: stored now, or found again (`replayed`)."""

    id: str
    org_id: str
    scope: str
    scope_id: str
    scope_seq: int
    kind: str
    author_id: str
    event: dict[str, Any]
    replayed: bool
    wg_id: str | None = None
    task_id: str | None = None
    session_id: str | None = None
    ref: str = ""
    notify: bool = False
    devices: frozenset[str] = field(default_factory=frozenset)
    """Active devices that read the scope (without the author): receivers of the `events` hint."""

    def result(self) -> dict[str, Any]:
        """The item of `results` in the response of `POST /v1/events`."""
        return {"id": self.id, "scope_id": self.scope_id, "scope_seq": self.scope_seq, "replayed": self.replayed}


@dataclass
class _Checked:
    """A new event that passed every check, waiting for storage."""

    index: int
    header: dict[str, Any]
    event: dict[str, Any]
    log: VerifiedLog
    author_kind: str
    notify: bool
    devices: frozenset[str]
    actor_id: str
    """The audit actor: the author, or the user of an agent author (ADR-082)."""
    support: bool = False
    """The author is a support person, no principal of the org (ADR-096)."""


def hub_error(error: CryptoError) -> HubError:
    """The API refusal of a crypto/log refusal (same codes; reader-only codes become their hub form)."""
    code = CRYPTO_FALLBACK.get(error.code, error.code)
    return HubError(code if code in ERROR_STATUSES else "request_invalid")


def _none(value: object) -> str | None:
    return None if value == "" else cast(str, value)


def stored_event(connection: Connection, event_id: str) -> tuple[dict[str, Any], str, int] | None:
    """The stored event with this `id` as `(event, scope_id, scope_seq)`, None if unknown."""
    record = connection.execute(
        "SELECT header_text, ct, sig, scope_id, scope_seq FROM hub.event WHERE id = %s", (event_id,)
    ).fetchone()
    if record is None:
        return None
    event = {"header": json.loads(record[0]), "ct": b64u_encode(bytes(record[1])), "sig": b64u_encode(bytes(record[2]))}
    return event, str(record[3]), int(record[4])


LATE_KINDS = frozenset({"ci.check", "test.run"})
"""Records a device may still bring for a moved session: the end of a test run it ran there (its log reference, ADR-087
section 5) is a record of the past, not output beside the successor. A `ci.check` is no output of the session at all:
the session only bears the checks the device's CI controller runs, and a repository's fixed session goes on bearing
those of its release pull requests after the hub moved its work (ADR-691, amendment of 2026-12-29)."""


def session_device(connection: Connection, header: Mapping[str, object]) -> str | None:
    """E7: the device the header's session runs on, if the session belongs to the header's task and workgroup. A
    session the hub moved off a failed device (`stopped` with `device_failed`, ADR-087 section 4) or off an outdated one
    (`stopped` with `runner_not_updated`, `agent_hub.failover.outdated`) has no device for an event the device stamped
    after the move: what a cut-off device produced beside the successor never reaches the task (earlier events of that
    session are still taken, and so are `LATE_KINDS`)."""
    record = connection.execute(
        "SELECT device_id, state = 'stopped' AND state_reason IN ('device_failed', 'runner_not_updated'), ended_at"
        " FROM hub.session WHERE id = %s AND task_id = %s AND wg_id = %s",
        (header["session"], header["task"], header["scope_id"]),
    ).fetchone()
    return _device_of(record, header)


def _device_of(record: Sequence[Any] | None, header: Mapping[str, object]) -> str | None:
    """`session_device` from the session's row `(device_id, moved off its device, ended_at)`, None for no row."""
    if record is None or record[0] is None:
        return None
    if record[1] and header["kind"] not in LATE_KINDS and parse_time(cast(str, header["ts"])) > record[2]:
        return None
    return str(record[0])


SESSIONS = (
    "SELECT id, task_id, wg_id, device_id,"
    " state = 'stopped' AND state_reason IN ('device_failed', 'runner_not_updated'), ended_at"
    " FROM hub.session WHERE id = ANY(%s::uuid[])"
)
"""The sessions of the session events of a call, in one read by the primary key (`_Facts`): E7 for all of them."""
EPOCHS = (
    "SELECT s.scope, s.scope_id, (SELECT e.created_at FROM hub.scope_epoch e WHERE e.scope = s.scope"
    " AND e.scope_id = s.scope_id ORDER BY e.epoch DESC LIMIT 1), h.seq, h.entry_hash"
    f" FROM unnest(%s::text[], %s::uuid[]) AS s (scope, scope_id) LEFT JOIN ({logs.PLATFORM_HEAD}) h ON true"
)
"""The receipt time of the current epoch of every scope of a call (E6 grace period; null for an unknown scope), in one
read by the primary key (`_Facts`), each row with the stored head of the platform log (null while that is empty), which
the call needs as well (`_Logs`)."""


def _as_uuid(value: object) -> UUID | None:
    """The UUID of a header value, None for one that is no UUID (such a value is looked up one by one, as before)."""
    try:
        return UUID(cast(str, value))
    except (TypeError, ValueError, AttributeError):
        return None


class _Facts:
    """What the checks of a call read per event - the session of a session event (E7) and the current epoch of a scope
    (E6) - read for every event of the call at once, before the first check (ADR-1191: no statement per event). A
    session header whose `session` or `task` is empty is read one by one with the statement of before
    (`session_device`), so its answer stays the same."""

    def __init__(self, connection: Connection, headers: Sequence[Mapping[str, object]]) -> None:
        """Send the two reads (in the pipeline of `_ask`); `read` takes their answers."""
        self._connection = connection
        sessions = sorted(
            {key for h in headers if h["kind"] in SESSION_KINDS and (key := _as_uuid(h["session"])) is not None}
        )
        # `scope_id` is a UUID in every checked header (E1, `event_format.check_header`)
        scopes = sorted(
            {(cast(str, h["scope"]), UUID(cast(str, h["scope_id"]))) for h in headers},
            key=lambda pair: (pair[0], str(pair[1])),
        )
        self._asked = (
            connection.execute(SESSIONS, (sessions,)) if sessions else (),
            connection.execute(EPOCHS, ([scope for scope, _id in scopes], [key for _scope, key in scopes]))
            if scopes
            else (),
        )
        self._sessions: dict[UUID, tuple[UUID, UUID, Any, bool, Any]] = {}
        self._epochs: dict[tuple[str, UUID], datetime | None] = {}
        self.head: tuple[int, str] | None = None
        """The stored head of the platform log, None while it is empty (and in a call without a scope)."""

    def read(self) -> None:
        sessions, epochs = self._asked
        for session, task, wg, device, moved, ended in sessions:
            self._sessions[UUID(str(session))] = (UUID(str(task)), UUID(str(wg)), device, moved, ended)
        for scope, key, created, seq, entry_hash in epochs:
            self._epochs[(str(scope), UUID(str(key)))] = created
            self.head = None if seq is None else (int(seq), str(entry_hash))

    def session_device(self, header: Mapping[str, object]) -> str | None:
        session, task, wg = (_as_uuid(header[name]) for name in ("session", "task", "scope_id"))
        if session is None or task is None or wg is None:
            return session_device(self._connection, header)
        found = self._sessions.get(session)
        if found is None or (found[0], found[1]) != (task, wg):
            return None
        return _device_of(found[2:], header)

    def rotated_at(self, scope: str, scope_id: str) -> datetime | None:
        """The receipt time of the current epoch of a scope of the call (E6): `EPOCHS` answers one row for every scope
        it was asked, null for an unknown scope."""
        return self._epochs[(scope, UUID(scope_id))]


CI_CHECK = "ci.check"
"""One check of a pull request head on the platform's own CI (ADR-691), bound by `ci_run_binding`."""


def _linked_session(connection: Connection, header: Mapping[str, object]) -> bool:
    """The header's session belongs to the header's task and workgroup and registered a pull-request link (CI-02)."""
    record = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.session s JOIN hub.pr_link l ON l.session_id = s.id"
        " WHERE s.id = %s AND s.task_id = %s AND s.wg_id = %s)",
        (header["session"], header["task"], header["scope_id"]),
    ).fetchone()
    return bool(cast(tuple[bool], record)[0])


HUB_RUN = (
    "SELECT h.session_id = %(session)s AND h.task_id = %(task)s AND h.wg_id = %(wg)s AND EXISTS (SELECT 1"
    " FROM hub.ci_check c JOIN hub.ci_placement p ON p.check_id = c.id WHERE c.head_id = h.id"
    " AND (p.target_id = %(author)s::uuid OR %(author)s::uuid = ANY (p.refused)))"
    " FROM hub.ci_head h WHERE h.id = %(run)s"
)
"""Whether the author carries a check of the run and the header names the session that bears it; no row for a run a
device's CI controller follows."""


def _of_hub(connection: Connection, header: Mapping[str, object]) -> bool | None:
    """`HUB_RUN` of the header; None for a run the hub does not order itself."""
    named = {"session": "session", "task": "task", "wg": "scope_id", "author": "author", "run": "ref"}
    row = connection.execute(HUB_RUN, {name: _as_uuid(header[field]) for name, field in named.items()}).fetchone()
    return None if row is None else bool(row[0])


def ci_run_binding(connection: Connection, header: Mapping[str, object]) -> None:
    """The hub's binding of a `ci.check` event (ADR-691 section 3; `author_not_writer` otherwise), after E1-E6:

    1. the header's session belongs to the header's task and workgroup, and it runs on the author device (E7's
       `session_device`) or registered a pull-request link - the binding the log of the same check has at its upload
       (CI-02, `agent_hub.contexts.store.own_session` with `elsewhere`, which answers a device route for its own view);
    2. the run (`ref`) is the author's: no stored `ci.check` names it with another author or another task. The first
       event of a run binds it; a device never writes into a run of another device, and a run never moves to another
       task. Run IDs are random UUIDv7 that the run's own device draws, so nobody else knows one before its first event
       is stored.

    A run the hub orders itself (`hub.ci_head`, ADR-1316 P11b) has its checks on several devices: each device the hub
    placed one of them on writes into it, for the session the hub's row names, and no other device does (`HUB_RUN`).
    """
    of_hub = _of_hub(connection, header)
    if of_hub is not None:
        if not of_hub:
            raise HubError("author_not_writer")
        return
    if session_device(connection, header) != header["author"] and not _linked_session(connection, header):
        raise HubError("author_not_writer")
    other = connection.execute(
        "SELECT 1 FROM hub.event WHERE kind = %s AND ref = %s AND (author_id <> %s OR task_id IS DISTINCT FROM %s)"
        " LIMIT 1",
        (CI_CHECK, header["ref"], header["author"], header["task"]),
    ).fetchone()
    if other is not None:
        raise HubError("author_not_writer")


class _Logs:
    """The verified logs of the orgs one call touches (given by the caller or loaded `FOR KEY SHARE`)."""

    def __init__(
        self, connection: Connection, given: Mapping[str, VerifiedLog] | None, root_key: bytes, orgs: set[str]
    ) -> None:
        """Send the lock of the rows of `orgs` - every org the call may ask for -, sorted (in the pipeline of `_ask`);
        `read` takes their answers. With given logs no row is locked."""
        self._connection = connection
        self._restricted = given is not None
        self._logs = dict(given or {})
        self._root_key = root_key
        self._excluded: dict[str, frozenset[str]] = {}
        self._platform_state: PlatformState | None = None
        self._platform_read = False
        locked = () if self._restricted else sorted(orgs)
        self._asked = {org: logs.org_row_shared(connection, UUID(org)) for org in locked}
        self._rows: dict[str, logs.OrgRow | None] = {}
        self._head: tuple[int, str] | None = None

    def read(self, head: tuple[int, str] | None) -> None:
        """Take the answers; `head` is the stored head of the platform log, read after the rows were locked."""
        self._rows = {org: asked() for org, asked in self._asked.items()}
        self._head = head

    def load(self, orgs: set[str]) -> None:
        """Load the logs of `orgs` in sorted order; with given logs, other orgs are refused."""
        for org in sorted(orgs):
            self.log(org)

    def log(self, org: str) -> tuple[VerifiedLog, frozenset[str]]:
        if org not in self._logs and self._restricted:
            raise HubError("header_invalid")
        if org not in self._logs:
            row = self._rows[org]
            if row is None:
                raise HubError("not_found")
            self._logs[org] = logs.verified_log(self._connection, row, self._platform())
        log = self._logs[org]
        if org not in self._excluded:
            platform = self._platform()
            self._excluded[org] = frozenset() if platform is None else platform.excluded(log.state)
        return log, self._excluded[org]

    def platform(self) -> PlatformState | None:
        """The verified platform state (support roster, decertified devices)."""
        return self._platform()

    def _platform(self) -> PlatformState | None:
        """The verified platform state, read once per call (one look at the platform log's head, not one per event,
        ADR-1191); the call checks every event against the same state."""
        if not self._platform_read:
            self._platform_state = logs.platform_state_at(self._connection, self._root_key, self._head)
            self._platform_read = True
        return self._platform_state


def _org_of(header: Mapping[str, object]) -> str:
    return str(UUID(cast(str, header["org"])))


def _task_in_scope(connection: Connection, header: Mapping[str, object], created: Mapping[str, str]) -> None:
    """Check 7: a task-bound kind names a task of the event's workgroup - the stored task's, or for a task the caller
    creates in this transaction (`created`: task ID -> workgroup ID) the one it creates it in, while no stored event of
    another scope names that ID (a refused `person.request` keeps its `task.meta` without a task) (`header_invalid`)."""
    if header["kind"] not in TASK_KINDS:
        return
    task, scope_id = cast(str, header["task"]), cast(str, header["scope_id"])
    row = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    if row is None and created.get(task) == scope_id:
        # a creation of this ID waits for a concurrent one (held until the commit), then reads both tables again
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (TASK_CREATE_LOCK, task))
        row = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if row is None:
            foreign = connection.execute(
                "SELECT 1 FROM hub.event WHERE task_id = %s AND scope_id <> %s LIMIT 1", (task, scope_id)
            ).fetchone()
            if foreign is None:
                return
    if row is None or str(row[0]) != scope_id:
        raise HubError("header_invalid")


def content_free(header: Mapping[str, object]) -> None:
    """Check 6a: a `session.tool` or `session.file` event carries the header `ref` `CONTENT_FREE_REF`, by which its
    runner states that it reduced the body to what may be stored (module docstring); any other is
    `409 client_outdated`."""
    if header["kind"] in CONTENT_FREE_KINDS and header["ref"] != CONTENT_FREE_REF:
        raise HubError("client_outdated")


def constraints_named(header: Mapping[str, object], author_kind: str) -> None:
    """Check 6b: a `settings.workgroup` event an agent signed names the digest of its merge constraints in its header
    `ref` (`CONSTRAINTS_REF_RE`, module docstring); any other is `409 client_outdated` and nothing is stored."""
    if header["kind"] != SETTINGS_KIND or author_kind != AGENT:
        return
    ref = header["ref"]
    if not isinstance(ref, str) or CONSTRAINTS_REF_RE.fullmatch(ref) is None:
        raise HubError("client_outdated")


def _check(
    connection: Connection,
    index: int,
    event: object,
    header: dict[str, Any],
    registry: _Logs,
    *,
    facts: _Facts,
    now: datetime,
    notify: bool,
    created: Mapping[str, str],
) -> _Checked:
    log, excluded = registry.log(_org_of(header))
    scope, scope_id = cast(str, header["scope"]), cast(str, header["scope_id"])
    device = facts.session_device(header) if header["kind"] in SESSION_KINDS else None
    roster = support.roster(registry.platform())
    check_event_hub(
        event,
        log,
        now=now,
        rotated_at=facts.rotated_at(scope, scope_id),
        session_device=device,
        excluded=excluded,
        support=roster,
        off=switched_off(),
    )
    content_free(header)
    author = cast(str, header["author"])
    principal = log.state.member(author)
    constraints_named(header, USER if principal is None else principal.kind)
    if header["kind"] == CI_CHECK:
        ci_run_binding(connection, header)
    _task_in_scope(connection, header, created)
    readers = log.state.readers(scope, scope_id, excluded)
    devices = frozenset(
        p
        for p in readers
        # devices never pull `ci.check` (`agent_hub.device.pull`): no hint for it
        if p != author and log.state.principals[p].kind == DEVICE and header["kind"] != CI_CHECK
    )
    return _Checked(
        index=index,
        header=header,
        event=cast(dict[str, Any], event),
        log=log,
        author_kind=USER if principal is None else principal.kind,
        notify=notify,
        devices=devices,
        actor_id=author if principal is None else principal.parent or author,
        # written under the support release (ADR-096): no principal, or a member without the write right itself
        support=principal is None
        or (
            principal.kind != DEVICE
            and scope == WG_SCOPE
            and header["kind"] in SUPPORT_KINDS
            and not log.state.can_write_wg(author, scope_id)
        ),
    )


def _replayed(header: Mapping[str, Any], event: dict[str, Any], scope_id: str, scope_seq: int) -> StoredEvent:
    unchanged()
    return StoredEvent(
        id=cast(str, header["id"]),
        org_id=cast(str, header["org"]),
        scope=cast(str, header["scope"]),
        scope_id=scope_id,
        scope_seq=scope_seq,
        kind=cast(str, header["kind"]),
        author_id=cast(str, header["author"]),
        event=event,
        replayed=True,
    )


@dataclass(frozen=True)
class _Prepared:
    """The row of a checked event as `_write` stores it, built before any scope head is locked: everything but its
    `scope_seq` (ADR-1191: no work of the interpreter between the lock of the scope heads and the commit that does not
    need the lock)."""

    item: _Checked
    id: UUID
    kind: str
    scope: str
    scope_id: str
    author: str
    wg: str | None
    task: str | None
    session: str | None
    ct: bytes
    sig: bytes
    ts: datetime
    header_text: str
    origin_seq: int | None
    audit: AuditRow | None
    """The audit row with every value but `scope_seq` in its detail, None for a kind of `BATCHED_KINDS`."""


def _prepare(item: _Checked, *, now: datetime, origin_seq: int | None) -> _Prepared:
    """The row of a checked event, decoded and built before the lock (`_Prepared`)."""
    header, data = item.header, item.event
    event_id, kind = cast(str, header["id"]), cast(str, header["kind"])
    scope, scope_id, author = cast(str, header["scope"]), cast(str, header["scope_id"]), cast(str, header["author"])
    ct = b64u_decode(data["ct"])
    wg = scope_id if scope == "wg" else _none(header["wg"])
    task, session = _none(header["task"]), _none(header["session"])
    audit = None
    if kind not in BATCHED_KINDS:  # the others are summarised by the audit job (ADR-063 section 4)
        audit = AuditRow(
            at=now,
            actor_kind=USER if item.author_kind == AGENT else item.author_kind,
            actor_id=UUID(item.actor_id),
            action="support.write" if item.support else "event.append",
            result="ok",
            org_id=UUID(cast(str, header["org"])),
            wg_id=None if wg is None else UUID(wg),
            task_id=None if task is None else UUID(task),
            session_id=None if session is None else UUID(session),
            device_id=UUID(author) if item.author_kind == DEVICE else None,
            target_kind="event",
            target_id=event_id,
            detail={"kind": kind, "scope": scope, "ct_bytes": len(ct)},
            event_id=UUID(event_id),
        )
    return _Prepared(
        item=item,
        id=UUID(event_id),
        kind=kind,
        scope=scope,
        scope_id=scope_id,
        author=author,
        wg=wg,
        task=task,
        session=session,
        ct=ct,
        sig=b64u_decode(data["sig"]),
        ts=parse_time(header["ts"]),
        header_text=canonical(header).decode("ascii"),
        origin_seq=origin_seq,
        audit=audit,
    )


TAKE_HEADS = (
    "INSERT INTO hub.scope_head AS h (scope_id, scope, seq)"
    " SELECT scope_id, scope, count FROM unnest(%s::uuid[], %s::text[], %s::bigint[]) AS n (scope_id, scope, count)"
    " ORDER BY scope_id ON CONFLICT (scope_id) DO UPDATE SET seq = h.seq + EXCLUDED.seq RETURNING h.scope_id, h.seq"
)
"""Every scope head of a call created if missing, locked and raised by the number of the call's checked events of its
scope, in one statement and in the sorted order of their IDs, so two calls never deadlock (`_lock_heads`): each head
is held until the commit, so its new events take the seqs below the returned one without a gap, and a rollback undoes
the increment."""
GIVE_BACK = (
    "UPDATE hub.scope_head h SET seq = h.seq - n.count FROM unnest(%s::uuid[], %s::bigint[]) AS n (scope_id, count)"
    " WHERE h.scope_id = n.scope_id"
)
"""The seqs a call took for events that E9 under the lock found stored after all (`_store`), given back while the
heads are still held, so the scope stays gapless; only for such a concurrent identical submission."""
STORED_EVENTS = "SELECT id, header_text, ct, sig, scope_id, scope_seq FROM hub.event WHERE id = ANY(%s::uuid[])"
"""The stored events with the IDs of a call: read once before the checks (`_known`) and once under the lock of its
scope heads (`_recheck`)."""
_EVENT_TYPES = (
    "uuid, bigint, uuid, text, uuid, uuid, uuid, uuid, uuid, text, text, text, integer, timestamptz, integer, text,"
    " bytea, bytea, integer, uuid, bigint, timestamptz"
)
"""The types of the columns of `INSERT_EVENTS`, in their order."""
INSERT_EVENTS = (
    "WITH stored AS (INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id,"
    " author_id, author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq,"
    " received_at) SELECT * FROM unnest("
    + ", ".join(f"%b::{kind.strip()}[]" for kind in _EVENT_TYPES.split(","))
    + ") AS e ORDER BY 1, 2)"
    " SELECT pg_notify(%b::text, payload) FROM unnest(%b::text[]) WITH ORDINALITY AS n (payload, position)"
    " ORDER BY position"
)
"""The new events of a call in one statement (`_write`, ADR-1191), with their notifications in the order of the events
when no live bus carries them (`agent_hub.events.notify.carried`); with one the array of payloads is empty, and
`pg_notify`, whose lock would hold up every other commit that notifies, does not run. The arrays go in psycopg's
binary format (`%b`), as those of the audit chain (`agent_hub.audit.chain`)."""
_EVENT_COLUMNS = (
    "id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind, ref, epoch, ts, lh, header_text, ct,"
    " sig, size, origin_device_id, origin_seq, received_at"
)
"""The columns of `hub.event` after `scope_id` and `scope_seq`, in the order of `_EVENT_TYPES`."""
HEADS_AND_EVENTS = (
    "WITH heads AS (INSERT INTO hub.scope_head AS h (scope_id, scope, seq)"
    " SELECT scope_id, scope, count FROM unnest(%b::uuid[], %b::text[], %b::bigint[]) AS n (scope_id, scope, count)"
    " ORDER BY scope_id ON CONFLICT (scope_id) DO UPDATE SET seq = h.seq + EXCLUDED.seq"
    " RETURNING h.scope_id AS head, h.seq AS seq),"
    " numbered AS (SELECT e.*, heads.seq - e.behind AS scope_seq FROM unnest("
    + ", ".join(f"%b::{kind.strip()}[]" for kind in _EVENT_TYPES.split(","))
    + ", %b::text[], %b::text[]) WITH ORDINALITY AS e (scope_id, behind, "
    + _EVENT_COLUMNS
    + ", text_before, text_after, position) JOIN heads ON heads.head = e.scope_id),"
    f" stored AS (INSERT INTO hub.event (scope_id, scope_seq, {_EVENT_COLUMNS})"
    f" SELECT scope_id, scope_seq, {_EVENT_COLUMNS} FROM numbered ORDER BY scope_id, scope_seq)"
    " SELECT position, scope_seq, CASE WHEN text_before <> ''"
    " THEN pg_notify(%b::text, text_before || scope_seq::text || text_after) END"
    " FROM numbered ORDER BY position"
)
"""`TAKE_HEADS` and `INSERT_EVENTS` in one statement (`send_events`): the heads are created if missing, locked in sorted
order and raised, each event takes the seq of its head less the events of its scope behind it, and its notification
holds that seq; with empty texts it notifies nothing, the live bus does (`INSERT_EVENTS`). The answer gives the seq of
each event by its position from 1. An event's insert needs the seq its head returned, so no event is written before
its head is held."""


def _counts(rows: Sequence[_Checked]) -> dict[UUID, int]:
    """The number of events of each scope."""
    counts: dict[UUID, int] = {}
    for item in rows:
        head = UUID(cast(str, item.header["scope_id"]))
        counts[head] = counts.get(head, 0) + 1
    return counts


def _lock_heads(connection: Connection, checked: Sequence[_Checked]) -> dict[UUID, int]:
    """Create, lock and raise the `scope_head` rows of the call's checked events, in sorted order (no deadlocks between
    calls), in one statement (`TAKE_HEADS`); the seq before the call's first new event of each scope."""
    kinds = {UUID(cast(str, item.header["scope_id"])): cast(str, item.header["scope"]) for item in checked}
    counts = _counts(checked)
    heads = sorted(counts)
    found = connection.execute(TAKE_HEADS, (heads, [kinds[head] for head in heads], [counts[head] for head in heads]))
    return {UUID(str(scope_id)): int(seq) - counts[UUID(str(scope_id))] for scope_id, seq in found}


def _lock_runs(connection: Connection, checked: Sequence[_Checked]) -> None:
    """Lock the runs of the call's `ci.check` events in sorted order (before the scope heads, so no head is held while
    a call waits for a run of another workgroup): two calls that bring the first event of one run - also into different
    workgroups - check its binding (`ci_run_binding`) one after the other."""
    for ref in sorted({str(item.header["ref"]) for item in checked if item.header["kind"] == CI_CHECK}):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{CI_CHECK}:{ref}",))


def _uuid(value: str | None) -> UUID | None:
    return None if value is None else UUID(value)


def _write(
    connection: Connection, rows: Sequence[_Prepared], before: Mapping[UUID, int], *, now: datetime
) -> list[StoredEvent]:
    """Store the prepared new events of a call under the locked and raised heads of their scopes (`before`: the seq
    of each head before them), in their order, with one statement for all of them: the rows with their notifications.
    Each event takes the next `scope_seq` of its scope in the order of `rows`, as one increment per event did. Their
    audit rows (with `scope_seq`) are appended by the caller in one `append_audits` after the last event (one lock, one
    head read and one insert, ADR-1191)."""
    following = dict(before)
    stored: list[StoredEvent] = []
    for row in rows:
        head = UUID(row.scope_id)
        following[head] += 1
        stored.append(_event(row, following[head]))
    columns = _columns(rows, stored, [event.scope_seq for event in stored], now=now)
    carried = event_notify.carried(connection)
    texts = [] if carried else [event_notify.payload(event) for event in stored]
    connection.execute(INSERT_EVENTS, (*columns, event_notify.CHANNEL, texts))
    if carried:
        event_notify.hold(connection, stored)
    for row in rows:
        if row.audit is None:
            deferred()
    return stored


def _event(row: _Prepared, scope_seq: int) -> StoredEvent:
    """The newly stored event of a prepared row at `scope_seq`."""
    header = row.item.header
    return StoredEvent(
        id=cast(str, header["id"]),
        org_id=cast(str, header["org"]),
        scope=row.scope,
        scope_id=row.scope_id,
        scope_seq=scope_seq,
        kind=row.kind,
        author_id=row.author,
        event=row.item.event,
        replayed=False,
        wg_id=row.wg,
        task_id=row.task,
        session_id=row.session,
        ref=cast(str, header["ref"]),
        notify=row.item.notify,
        devices=row.item.devices,
    )


def _columns(
    rows: Sequence[_Prepared], events: Sequence[StoredEvent], second: Sequence[int], *, now: datetime
) -> list[list[Any]]:
    """The columns of the rows as `INSERT_EVENTS` and `HEADS_AND_EVENTS` take them; `second` is the second column: the
    `scope_seq` of each event, or how many events of its scope follow it."""
    values = [
        (
            UUID(row.scope_id),
            number,
            row.id,
            row.scope,
            UUID(event.org_id),
            _uuid(row.wg),
            _uuid(row.task),
            _uuid(row.session),
            UUID(row.author),
            row.item.author_kind,
            row.kind,
            event.ref,
            row.item.header["epoch"],
            row.ts,
            row.item.header["lh"],
            row.header_text,
            row.ct,
            row.sig,
            len(row.ct),
            None if row.origin_seq is None else UUID(row.author),
            row.origin_seq,
            now,
        )
        for row, event, number in zip(rows, events, second, strict=True)
    ]
    return [list(column) for column in zip(*values, strict=True)]


def _audits(rows: Sequence[_Prepared], stored: Sequence[StoredEvent]) -> list[AuditRow]:
    """The audit rows of the stored events, in their order, each with its `scope_seq`."""
    found: list[AuditRow] = []
    for row, event in zip(rows, stored, strict=True):
        if row.audit is not None:
            detail = row.audit.detail
            numbered = {"kind": detail["kind"], "scope": detail["scope"], "scope_seq": event.scope_seq}
            found.append(replace(row.audit, detail={**numbered, "ct_bytes": detail["ct_bytes"]}))
    return found


def _recheck(connection: Connection, checked: Mapping[int, _Checked]) -> dict[int, StoredEvent]:
    """E9 again under the scope-head lock, for every event of the call in one read: a concurrent call that stored the
    same `id` has committed by now; such an event is a replay when its content is the same byte for byte, and other
    content under that `id` is refused here by `check_replay` itself (`event_conflict`, raised before any event row of
    the call is written; the scope heads `_lock_heads` upserted are rolled back with the transaction)."""
    ids = [UUID(cast(str, item.header["id"])) for item in checked.values()]
    found: dict[UUID, tuple[dict[str, Any], str, int]] = {}
    for event_id, header_text, ct, sig, scope_id, scope_seq in connection.execute(STORED_EVENTS, (ids,)):
        found[UUID(str(event_id))] = (_event_of(header_text, ct, sig), str(scope_id), int(scope_seq))
    replays: dict[int, StoredEvent] = {}
    for index, item in checked.items():
        stored = found.get(UUID(cast(str, item.header["id"])))
        if stored is not None and check_replay(stored[0], item.event):
            replays[index] = _replayed(item.header, item.event, stored[1], stored[2])
    return replays


ROUTED_KINDS = frozenset({"milestone.profile", "milestone.item"})
"""Kinds only their own route stores (`append_events(routed=True)`): the title, goal and checklist texts of a
milestone, which need the finer right of a manager or a contributor (ADR-1049 sections 2 and 5) that the kind matrix -
`org_member` in the org scope, `wg_write` in the wg scope - cannot express. No generic way into `hub.event` takes
them."""

_state: dict[str, frozenset[str]] = {}


def configure(off_kinds: frozenset[str] = frozenset()) -> None:
    """Set the event kinds this hub process does not take: the kinds of a feature that is off in its environment
    (`agent_hub.features.Switches.off_kinds`; ADR-906 section 12, invariant 10). The app sets them when it is built
    (`agent_hub.app.create_app`), for every way into `hub.event` at once; code that runs without an app takes every
    kind of the matrix. An event of such a kind is refused like a kind the matrix does not have
    (`kind_not_allowed`) - by rule E3 itself, so in the same place of the checks and with the same answer for every
    caller, a writer of the scope or not -, before anything is stored or replayed; stored events of the kind stay as
    they are.

    The gate is one per process, like the registry of the task fields (`agent_hub.tasks.fields.configure`): a second
    app built in the same process replaces the first one's gate. A hub process runs one app; tests that build apps of
    both switch states set the gate for the app they ask (the fixture of `tests/platform/hub/conftest.py` builds one
    app per test)."""
    _state["off_kinds"] = off_kinds


def switched_off() -> frozenset[str]:
    """The event kinds this hub process does not take (`configure`)."""
    return _state.get("off_kinds", frozenset())


def served(kinds: frozenset[str]) -> frozenset[str]:
    """`kinds` without those of a feature that is off here: the kinds a request may name. Every route that takes
    the name of an event kind from a request checks it against this - the scope reads
    (`agent_hub.events.routes.parse_kinds`) and the device pull (`agent_hub.device.pull.check_kinds`) -, so a kind
    of a switched-off feature is answered there exactly like a name that is no kind."""
    return kinds - switched_off()


def _headers(events: Sequence[object]) -> list[dict[str, Any] | Exception]:
    """The checked header of every event (checks 1), or what its check raised, raised again in the order of the events
    (`append_events`), so the first failing check of the call still gives the code."""
    found: list[dict[str, Any] | Exception] = []
    for event in events:
        try:
            found.append(event_format.check_header(require_keys(event, EVENT_KEYS)["header"]))
        except Exception as error:  # raised again at the event's place in `append_events`
            found.append(error)
    return found


def _event_of(header_text: str, ct: bytes, sig: bytes) -> dict[str, Any]:
    return {"header": json.loads(header_text), "ct": b64u_encode(bytes(ct)), "sig": b64u_encode(bytes(sig))}


class _Known:
    """The stored events with the IDs of a call (E9), read at once before the first check (ADR-1191); the `id` of a
    checked header is a UUID (E1, `event_format.check_header`)."""

    def __init__(self, connection: Connection, ids: Sequence[UUID]) -> None:
        """Send the read (in the pipeline of `_ask`); `read` takes its answer."""
        self._asked = connection.execute(STORED_EVENTS, (ids,)) if ids else ()
        self._found: dict[UUID, tuple[dict[str, Any], str, int]] = {}

    def read(self) -> None:
        for event_id, header_text, ct, sig, scope_id, scope_seq in self._asked:
            self._found[UUID(str(event_id))] = (_event_of(header_text, ct, sig), str(scope_id), int(scope_seq))

    def find(self, event_id: str) -> tuple[dict[str, Any], str, int] | None:
        return self._found.get(UUID(event_id))


def _known(connection: Connection, headers: Sequence[dict[str, Any] | Exception]) -> _Known:
    """One read of the stored events with the IDs of the call's headers (`_Known`); none for a kind switched off."""
    off = switched_off()
    return _Known(
        connection,
        sorted(
            {
                UUID(cast(str, header["id"]))
                for header in headers
                if not isinstance(header, Exception) and header["kind"] not in off
            }
        ),
    )


def _ask(
    connection: Connection,
    headers: Sequence[dict[str, Any] | Exception],
    author: str,
    given: Mapping[str, VerifiedLog] | None,
    root_key: bytes,
) -> tuple[_Known, _Logs, _Facts]:
    """What the checks of a call read, in one pipeline (module docstring). A call with an event that ends it before any
    org is looked at (a malformed header, another author) reads the stored events alone and locks no org. The answers
    decide nothing here: a replay, an unknown org and every other refusal are found in the order of the events."""
    own: list[dict[str, Any]] = []
    for header in headers:
        if isinstance(header, Exception) or header["author"] != author:
            own = []  # the call is refused at this event, whatever stands before it
            break
        own.append(header)
    with connection.pipeline() if own else nullcontext():
        known = _known(connection, headers)
        registry = _Logs(connection, given, root_key, {_org_of(header) for header in own})
        facts = _Facts(connection, own)
    known.read()
    facts.read()
    registry.read(facts.head)
    return known, registry, facts


def append_events(
    connection: Connection,
    events: Sequence[object],
    author: str,
    *,
    now: datetime,
    root_key: bytes,
    logs: Mapping[str, VerifiedLog] | None = None,
    notify: Sequence[bool] | None = None,
    origin_seqs: Sequence[int] | None = None,
    created_tasks: Mapping[str, str] | None = None,
    routed: bool = False,
    audits: bool = False,
    before_audit: Callable[[], None] | None = None,
) -> list[StoredEvent]:
    """Check and store `events` of `author` atomically in the caller's transaction (module docstring).

    `audits`: the caller takes the audit lock later in the transaction, so a call that stores an event takes it before
    the scope heads also when no event of its own gets an audit row (`BATCHED_KINDS`). `before_audit` runs in a call
    that stores an event behind the org rows and right before the place of that lock: a caller of `audits` that must not
    wait for it takes it there without waiting or raises (`agent_hub.outbox.process`, rule 2d).

    `routed`: the caller is the one route of the kinds of `ROUTED_KINDS` and has checked the finer right the kind
    matrix cannot express; every other caller - `POST /v1/events`, the events beside an org log batch, a device outbox
    push, the areas - gets such an event refused as `kind_not_allowed` before anything is stored or replayed.

    `logs` maps an org ID to the verified log to check against instead of the stored one (the orgs area passes the
    log after its batch, whose entries are stored in the same transaction); the call is then restricted to these orgs
    (an event of another org is `header_invalid`). `notify` holds the `notify` flag of every event (default: none
    set); `origin_seqs` the `origin_seq` of every event of a device outbox push (`origin_device_id` = author);
    `created_tasks` maps the ID of a task the caller creates in this transaction (not stored yet) to its workgroup
    (check 7). Refusals
    raise `HubError`; the results keep the order of `events`. Lock order (callers must keep it): org rows
    (`FOR KEY SHARE`, sorted), the creation lock of check 7 (only for a task in `created_tasks`), the audit lock (when
    an event of the call gets an audit row), then the `scope_head` rows (sorted). A caller that audits later in the
    transaction although none of its events does names `audits` (module docstring).
    """
    try:
        ready = _ready(
            connection,
            events,
            author,
            now=now,
            root_key=root_key,
            logs=logs,
            notify=notify,
            origin_seqs=origin_seqs,
            created_tasks=created_tasks,
            routed=routed,
        )
        if ready.checked and before_audit is not None:
            before_audit()
        stored = _store(connection, ready.checked, ready.prepared, now=now, audits=audits) if ready.checked else {}
    except CryptoError as error:
        raise hub_error(error) from None
    return _finished(connection, ready, stored)


@dataclass(frozen=True)
class Ready:
    """The events of a call that passed every check, with their rows, before any scope head is locked."""

    results: list[StoredEvent | tuple[bool, int]]
    checked: dict[int, _Checked]
    prepared: dict[int, _Prepared]


def _finished(connection: Connection, ready: Ready, stored: Mapping[int, StoredEvent]) -> list[StoredEvent]:
    """The result of every event of a call once its new ones are `stored`, after the hooks ran on these."""
    final = [_resolve(item, stored) for item in ready.results]
    hooks.run(connection, [item for item in final if not item.replayed])
    return final


def check_events(
    connection: Connection,
    events: Sequence[object],
    author: str,
    *,
    now: datetime,
    root_key: bytes,
    origin_seqs: Sequence[int] | None,
) -> Ready:
    """The checks of `append_events` alone, for events whose caller takes the scope heads later (`send_events`): the
    organizations' rows are held `FOR KEY SHARE` from here on, no scope head is locked yet. Never for a `ci.check`: its
    run is checked again under a lock before the heads (`_lock_runs`), which only `append_events` takes."""
    try:
        ready = _ready(connection, events, author, now=now, root_key=root_key, origin_seqs=origin_seqs)
    except CryptoError as error:
        raise hub_error(error) from None
    if any(row.kind == CI_CHECK for row in ready.prepared.values()):
        raise ValueError("a `ci.check` takes its scope head with `append_events`")
    return ready


def check_alone(connection: Connection, event: object, author: str, *, now: datetime, root_key: bytes) -> None:
    """The checks of `append_events` for one event, of any kind, without storing it and without a scope head: raises
    its refusal. A caller whose call was refused finds the refused events with it before it takes any head
    (`agent_hub.outbox.process.store_events`)."""
    try:
        _ready(connection, [event], author, now=now, root_key=root_key)
    except CryptoError as error:
        raise hub_error(error) from None


def recheck_events(connection: Connection, ready: Ready) -> Ready:
    """E9 again for checked events, once the caller holds a lock that every other call with the same events takes (a
    repeated registration: the audit lock): an event stored since the checks is a replay, or `event_conflict` with
    other content; the others stay to be stored by `send_events`."""
    found = _recheck(connection, ready.checked) if ready.checked else {}
    if not found:
        return ready
    return Ready(
        results=[
            item if isinstance(item, StoredEvent) or item[1] not in found else _resolve(item, found)
            for item in ready.results
        ],
        checked={index: item for index, item in ready.checked.items() if index not in found},
        prepared={index: row for index, row in ready.prepared.items() if index not in found},
    )


def first_events(ready: Ready, count: int) -> Ready:
    """The first `count` events of checked ones, for a caller that stores the rest with a later call, which checks them
    again."""
    return Ready(
        results=ready.results[:count],
        checked={index: item for index, item in ready.checked.items() if index < count},
        prepared={index: row for index, row in ready.prepared.items() if index < count},
    )


def send_events(connection: Connection, ready: Ready, *, now: datetime) -> Callable[[], list[StoredEvent]]:
    """Take the scope heads of the checked events and store them in one statement (`HEADS_AND_EVENTS`), which a caller
    sends as late as it can, so the heads are held for the statements behind it and the commit alone
    (ADR-1191). The returned call reads its answer once the pipeline has ended: the result of every event, as
    `append_events` gives it. There is no second look for replays under the heads: an identical event that another call
    stored since the checks is a unique violation of the event's ID, which the caller answers with a run of
    `append_events`.

    When one of the events gets an audit row of its own, the audit lock comes before the heads, as in `append_events`,
    and the audit rows are appended right after the events: they name the seqs, so their answer is read here."""
    rows = list(ready.prepared.values())
    if not rows:
        return lambda: _finished(connection, ready, {})
    audited = any(row.audit is not None for row in rows)
    if audited:
        wait_audit_lock(connection)
    counts = _counts([row.item for row in rows])
    scopes = {UUID(row.scope_id): row.scope for row in rows}
    heads = sorted(counts)
    left = dict(counts)
    events: list[StoredEvent] = []
    behind: list[int] = []
    for row in rows:
        head = UUID(row.scope_id)
        left[head] -= 1
        behind.append(left[head])  # the events of the scope that follow this one: its seq is the head's less these
        events.append(_event(row, 0))
    columns = _columns(rows, events, behind, now=now)
    carried = event_notify.carried(connection)
    texts = [("", "") if carried else event_notify.payload_around(event) for event in events]
    sent = connection.execute(
        HEADS_AND_EVENTS,
        (
            heads,
            [scopes[head] for head in heads],
            [counts[head] for head in heads],
            *columns,
            [before for before, _after in texts],
            [after for _before, after in texts],
            event_notify.CHANNEL,
        ),
    )
    if any(row.audit is None for row in rows):
        deferred()

    def numbered() -> dict[int, StoredEvent]:
        """The events by their place in the call, each with its seq."""
        seqs = {int(position): int(seq) for position, seq, _notified in sent.fetchall()}
        return {
            row.item.index: replace(event, scope_seq=seqs[position])
            for position, (row, event) in enumerate(zip(rows, events, strict=True), start=1)
        }

    early = numbered() if audited else None
    if early is not None:
        append_audits(connection, _audits(rows, list(early.values())))

    def read() -> list[StoredEvent]:
        stored = numbered() if early is None else early
        if carried:
            event_notify.hold(connection, stored.values())
        return _finished(connection, ready, stored)

    return read


def _ready(
    connection: Connection,
    events: Sequence[object],
    author: str,
    *,
    now: datetime,
    root_key: bytes,
    logs: Mapping[str, VerifiedLog] | None = None,
    notify: Sequence[bool] | None = None,
    origin_seqs: Sequence[int] | None = None,
    created_tasks: Mapping[str, str] | None = None,
    routed: bool = False,
) -> Ready:
    """Every check of `append_events` and the rows of the events, under no scope head."""
    flags = list(notify) if notify is not None else [False] * len(events)
    if len(flags) != len(events):
        raise ValueError("notify must have one flag per event")
    origins: list[int | None] = list(origin_seqs) if origin_seqs is not None else [None] * len(events)
    if len(origins) != len(events):
        raise ValueError("origin_seqs must have one origin_seq per event")
    results: list[StoredEvent | tuple[bool, int]] = []
    pending: list[tuple[int, object, dict[str, Any], bool]] = []
    seen: dict[str, tuple[dict[str, Any], int]] = {}
    headers = _headers(events)
    known, registry, facts = _ask(connection, headers, author, logs, root_key)
    for index, (event, flag, header_or_error) in enumerate(zip(events, flags, headers, strict=True)):
        if isinstance(header_or_error, Exception):
            raise header_or_error
        header = header_or_error
        if header["kind"] in ROUTED_KINDS and not routed:
            raise HubError("kind_not_allowed")
        if header["author"] != author:
            raise HubError("forbidden")
        if flag and header["kind"] not in NOTIFY_ALLOWED:
            raise HubError("request_invalid")
        event_id = cast(str, header["id"])
        if event_id in seen:
            earlier, position = seen[event_id]
            check_replay(earlier, event)
            results.append((True, position))
            continue
        # a kind of a switched-off feature is refused by E3 (`_check`), in the place and for every caller as a
        # kind the matrix does not have - which has no stored event, so none of such a kind is replayed either
        found = None if header["kind"] in switched_off() else known.find(event_id)
        if found is not None and check_replay(found[0], event):
            results.append(_replayed(header, cast(dict[str, Any], event), found[1], found[2]))
            continue
        seen[event_id] = (cast(dict[str, Any], event), index)
        pending.append((index, event, header, flag))
        results.append((False, index))
    registry.load({_org_of(header) for _index, _event, header, _flag in pending})
    checked = {
        index: _check(
            connection,
            index,
            event,
            header,
            registry,
            facts=facts,
            now=now,
            notify=flag,
            created=created_tasks or {},
        )
        for index, event, header, flag in pending
    }
    # nobody puts words into a running review of a release (a replayed event stands already; a whiteboard entry above
    # the task level names no task)
    told = {item[2]["task"] for item in pending if item[2]["kind"] in review_runs.WORDS and item[2]["task"]}
    review_runs.require_none(connection, told - set(created_tasks or ()))
    # every row is built before the first scope head is locked: under the locks only the statements run
    prepared = {index: _prepare(item, now=now, origin_seq=origins[index]) for index, item in checked.items()}
    return Ready(results, checked, prepared)


def _store(
    connection: Connection,
    checked: Mapping[int, _Checked],
    prepared: Mapping[int, _Prepared],
    *,
    now: datetime,
    audits: bool,
) -> dict[int, StoredEvent]:
    """The storage of the checked events of a call (module docstring, "Then storage"): the audit lock when one of them
    gets an audit row, their heads locked, E9 again, the new rows written and their audit rows appended; the stored or
    replayed event by position."""
    if audits or any(row.audit is not None for row in prepared.values()):
        # waited for before the heads: a call that holds a head never waits for a writer of another scope
        wait_audit_lock(connection)
    _lock_runs(connection, list(checked.values()))
    before = _lock_heads(connection, list(checked.values()))
    stored = _recheck(connection, checked)
    fresh = [row for index, row in prepared.items() if index not in stored]
    if stored:
        # a concurrent identical submission committed before the lock: give its seqs back while the heads are held
        taken, kept = _counts(list(checked.values())), _counts([row.item for row in fresh])
        heads = sorted(head for head in taken if taken[head] != kept.get(head, 0))
        connection.execute(GIVE_BACK, (heads, [taken[head] - kept.get(head, 0) for head in heads]))
    runs: dict[str, tuple[str, str]] = {}
    for row in fresh:
        _check_locked(connection, row.item, runs)
    written = _write(connection, fresh, before, now=now) if fresh else []
    stored.update((row.item.index, event) for row, event in zip(fresh, written, strict=True))
    # the audit rows of every stored event in one append, after the last event, under the audit lock taken above
    append_audits(connection, _audits(fresh, written))
    return stored


def _check_locked(connection: Connection, item: _Checked, runs: dict[str, tuple[str, str]]) -> None:
    """The checks of an event that hold only under the locks (`_store`): a `ci.check` again under its run's lock - a
    first event of the run that a concurrent call stored has committed now. The new events of the call are written
    together after all of these checks (`_write`), so a run is also checked against the earlier new `ci.check` events
    of the same call (`runs`: run -> its author and task): the first binds the run, and a later one of the same run with
    another author or task is `author_not_writer`, as when each event was stored before the next one was checked
    (ADR-691: a run never moves to another task). No other check of an event reads events stored by the same call."""
    header = item.header
    if header["kind"] != CI_CHECK:
        return
    run, bound = cast(str, header["ref"]), (cast(str, header["author"]), cast(str, header["task"]))
    if runs.get(run, bound) != bound:
        raise HubError("author_not_writer")
    ci_run_binding(connection, header)
    runs[run] = bound


def _resolve(item: StoredEvent | tuple[bool, int], stored: Mapping[int, StoredEvent]) -> StoredEvent:
    """The result of one position: a replay of a stored event, the event stored for this position, or a repetition
    of an event earlier in the same call (a replay of that one)."""
    if isinstance(item, StoredEvent):
        return item
    repeat, index = item
    found = stored[index]
    return replace(found, replayed=True, notify=False, devices=frozenset()) if repeat else found
