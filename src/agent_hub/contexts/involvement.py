"""Who took part in a pull request: every task and session with its role and time (ADR-650; 03-api.md sections 4.6
and 6.1, 02-data-model.md section 2.4 `pr_involvement`).

The hub cannot read which pull request a row names (04-crypto.md section 4.11): like a link (`agent_hub.contexts.store`)
a row carries the opaque tag of the pull request under a workgroup epoch and the sealed body of section 4.11a, bound to
the workgroup, epoch, tag, the row's task and its origin (`device:<session>` or `user:<person>`).

**A device's row** (`register`, `POST /v1/device/pr-involvement {session_id, operation_id, epoch, tag, role, sealed,
pull?}`, `device:session`): the session must exist (`404 not_found`), have run on the calling device in a workgroup
the device serves (`403 forbidden`; a subagent's session too), the epoch must be one of the workgroup (`400
request_invalid` at
`/epoch`). The operation must be one the hub knows and whose end reached it (`404 not_found` otherwise, so the runner
retries while the operation's registration or its last transition is still on its way through the outbox), of that
session and `succeeded` (`400` at `/operation_id`), and its type must allow the role (`ROLES`, `400` at `/role`). The
row takes the operation's ID, the session's task and the hub's time of the operation's end. The same row again - also
sealed anew, as a retry does, or under a newer epoch with the stored tag among its `aliases`; the stored row stays - is
`replayed`; the operation's ID with another pull request or role is `409 id_conflict`. A new row is audited
`pr.involved {epoch, role}` (actor the device). A new row of
role `created`, `adopted` or `resolved_conflicts` (`LINKING`) for a tag no link names yet links it to the session's
task with the row's body, as the device's link would (`store.new_link`, audited `session.pr_linked`; ADR-608
amendment of 2026-12-12), so the task has its counts, its badge and its conflict watch with this request. A tag linked
already - to whichever task - stays as it is, but for one case: the place of a link that an adoption or a
`github.merge_base` of another session made is the creator's, so a `created` row takes it over in this transaction
(`store.take_adopted`), whichever row came first. For a core repository (ADR-1137
section 6) the row carries `pull {repo, number}` in the clear besides the tag, and the hub writes the pull request's
task link with the new row (`agent_hub.pulls.tasks.link_operation`): only for a repository it lists; for every
repository the hub keeps the pull request with the row's tag (`agent_hub.pulls.linked.name`, ADR-1316 D-2: the device's
list names every repository the installation reaches), so a link of it leaves the open list once it ended; a replay
writes neither. A `pull` of a session outside the core organization is refused (`400`
at `/pull`, `tasks.check_pull`), before anything is stored. A new row takes the global audit lock before the link and
its audit (the lock order of migration `20261214231556_core_pull_claimed`: the audit lock, the task, the repository,
the pull request rows), so it never holds the locks of a link while it waits for the audit lock. Its insert holds only
the key share of its task's row by then (the foreign key), which no writer of the task waits for
(`agent_hub.sessions.taskstate.ROW_LOCK`).

**An adoption that turns out to be the creation** (`_raise`): a device registers a pull request its session found open
at once as `adopted`, also while it does not know yet which of its sessions opened it, and the same operation once more
as `created` when it knows (the runner's `operations.creations`). The row of the same session, operation and pull
request (its tag, or one of `aliases` after a rotation of the key) then takes the role `created` (`hub.row_history`
keeps the row before), a core repository's pull request gets one more task link of that role, and the change is audited
like a new row. The session's own link, sealed as adopted until then, gets the body of this row (`store.reseal`), so no
reader takes it for an adoption's any more. Only from `adopted` to `created`: every other pair stays `409 id_conflict`,
and the same request again is `replayed`.

**A release pull request** (`register_release`, `release` true; ADR-4675, the runner's op `release`): the CI controller
of the device opened it by a release rule, so no operation created it. The session is the one of the repository's fixed
task, `role` is `created`, `pull` names it with its head, and `operation_id` is an ID the device derives; one that names
an operation is refused (`400` at `/operation_id`). The hub keeps its state (`agent_hub.pulls.covered.created.keep`) and
audits `pr.involved`, but writes no row here, no name of the tag (`hub.pr_link_pull`), no row of
`hub.pull_record_pull`, no link and no task link: the merge, auto-merge, the review records and the start of checks read
those as the work of a task's operation (`agent_hub.automerge.admins.OUTSIDE`, `agent_hub.cistart.store.PULL_OUTSIDE`),
and no task works on a release pull request. One the hub keeps already is `replayed`.

**A person's row** (`ask`, `POST /v1/workgroups/{wg}/pr-involvement {id, epoch, tag, sealed, task_id, role}`, `wg:write`
checked by the route): a person asked a task to work on the pull request (`role` `asked`, e.g. `pr fix-conflicts`).
The task must lie in the workgroup (`400` at `/task_id`) and the epoch be the workgroup's current one (`400
epoch_stale`). The client chooses `id` (a UUIDv7; never the ID of an operation, whose row is the device's: `400` at
`/id`): the same request again (also sealed anew) answers `created: false`
with the stored row; another person, task, tag or role under that ID is `409 id_conflict`. A new row is audited
`pr.involved {epoch, role}` (actor the user).

**Reading** (`read`, `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`, `wg:read` checked by the route): the link
of the tag (`link`, the `pr_link` row without epoch and tag - `store.tag_link`, with its `outcome` and `outcome_at`
and its `watch` of ADR-608 - or null: a pull request a session pushed to or commented on without opening it has none),
every involvement row oldest first (`involved`, at most `INVOLVED_MAX`, `truncated` when there are more) and every task
those name (`tasks`, at most `TASKS_MAX`, the link's task first, then by first involvement) with its state and its
sessions - the main sessions and the subagents under them, oldest first, at most `SESSIONS_MAX` per task
(`sessions_truncated`). A tag without link and without involvement answers the empty form (`link` null, no rows, no
tasks), so a `404` means only a hub without the route (a client reads the link then). Only rows of the workgroup are
read, so a reader sees only the workgroups they may read; a pull request of several workgroups has a tag in each
(another key) and is read once per workgroup. With `before` or `limit` the route answers one page of the tasks,
newest first, with their total (`agent_hub.contexts.took_part`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.contexts import same, store, watch
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.models.names import label_sql
from agent_hub.pulls import linked, renames, tasks
from agent_hub.pulls.covered import created
from agent_hub.records import contained, outside, outside_hold
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.work import served
from agent_hub.tasks import obligations

Connection = psycopg.Connection[Any]
INVOLVED = "pr.involved"
INVOLVED_MAX = 1000
TASKS_MAX = 100
SESSIONS_MAX = 200
ROLES: dict[str, frozenset[str]] = {
    # `adopted`: the operation found the pull request open already (`result.existing`, CI-02) and did not create it
    "github.create_pull_request": frozenset({"created", "adopted"}),
    "github.push": frozenset({"pushed"}),
    "github.rebase": frozenset({"rebased"}),
    "github.merge_base": frozenset({"resolved_conflicts"}),
    "github.comment": frozenset({"commented", "reviewed"}),
    "review.verdict": frozenset({"reviewed"}),
    "github.update_pull_request": frozenset({"updated"}),
    "github.merge": frozenset({"merged"}),
    "github.get_pull_request": frozenset({"read"}),
    "github.list_commits": frozenset({"read"}),
    "github.list_reviews": frozenset({"read"}),
}
"""The roles each operation type may register (module docstring)."""
INVOLVED_SIGNAL = "link.involved"
"""The internal signal (`wg_id`, `epoch`, `tag`, `alone`) after a device's new row: its task may be the watching one of
the link from then on, also of one that ended and owes an obligation (`agent_hub.contexts.signals`). `alone`: 1 when
the row made or marked no link and named no pull request, so nothing shows on a link of another pull request."""
LINKING = frozenset({"created", "adopted", "resolved_conflicts"})
"""The roles of `github.create_pull_request` and `github.merge_base` whose new row links a tag nothing links yet to the
row's task (module docstring, "A device's row"; ADR-608 amendment of 2026-12-12): a pull request a task continues
without any link is watched like a link, never only on the device. An `adopted` or `resolved_conflicts` row links until
the creator's comes, which takes the link over: all of them take the workgroup's lock of `same` before they read the
link, so neither misses the other's."""
UNFINISHED = frozenset({"received", "accepted", "executing"})
"""States of an operation whose end has not reached the hub yet: its row is answered `not_found` (retried)."""
_COLUMNS = "id, task_id, session_id, user_id, role, sealed, at, epoch, tag"


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def row_json(row: tuple[Any, ...]) -> dict[str, Any]:
    """`pr_involvement_row` of `_COLUMNS` (without epoch and tag, which the reader named)."""
    return {
        "id": str(row[0]),
        "task_id": str(row[1]),
        "session_id": None if row[2] is None else str(row[2]),
        "user_id": None if row[3] is None else str(row[3]),
        "role": row[4],
        "sealed": row[5],
        "at": format_time(row[6]),
    }


def _find(connection: Connection, row_id: UUID | str) -> tuple[Any, ...] | None:
    return cast(
        tuple[Any, ...] | None,
        connection.execute(f"SELECT {_COLUMNS} FROM hub.pr_involvement WHERE id = %s", (row_id,)).fetchone(),
    )


def _same(found: tuple[Any, ...], epoch: int, tag: str, role: str) -> bool:
    """Whether a stored row names the same pull request in the same role. The sealed body is not compared: a retry
    seals it again under a fresh nonce, and the stored one stays."""
    return (found[7], found[8], found[4]) == (epoch, tag, role)


def _audit(
    connection: Connection,
    *,
    at: datetime,
    actor: tuple[str, UUID],
    org_wg: tuple[UUID, UUID],
    task_id: UUID,
    tag: str,
    epoch: int,
    role: str,
    session_id: UUID | None = None,
    device_id: UUID | None = None,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=at,
            actor_kind=actor[0],
            actor_id=actor[1],
            action=INVOLVED,
            result="ok",
            org_id=org_wg[0],
            wg_id=org_wg[1],
            task_id=task_id,
            session_id=session_id,
            device_id=device_id,
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch, "role": role},
        ),
    )


def _session(connection: Connection, view: DeviceView, device: UUID, session_id: str, epoch: int) -> store.SessionRow:
    """The device's session of a registration, whose workgroup has the epoch (`400` at `/epoch` otherwise)."""
    session = store.own_session(connection, view, device, session_id, main=False)
    known = connection.execute(
        "SELECT 1 FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s AND epoch = %s", (session.wg_id, epoch)
    ).fetchone()
    if known is None:
        raise _invalid("/epoch")
    return session


def register_release(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    session_id: str,
    operation_id: str,
    epoch: int,
    tag: str,
    pull: tuple[str, int],
    head: str,
    now: datetime,
    home: str | None,
) -> bool:
    """Keep the state of the release pull request `pull` at `head` the device's CI controller opened (module docstring);
    True when the hub keeps it already. `home` is the organization the hub's reader reads for."""
    session = _session(connection, view, device, session_id, epoch)
    if connection.execute("SELECT 1 FROM hub.operation WHERE id = %s", (operation_id,)).fetchone() is not None:
        raise _invalid("/operation_id")
    # the audit lock first, as in `register`: no writer of the rows of `created` takes it while it holds one of them
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    if not created.keep(connection, session.org_id, pull, head, now=now, home=home):
        recorder.unchanged()
        return True
    _audit(
        connection,
        at=now,
        actor=("device", device),
        org_wg=(session.org_id, session.wg_id),
        task_id=session.task_id,
        tag=tag,
        epoch=epoch,
        role="created",
        session_id=session.session_id,
        device_id=device,
    )
    return False


def _under_every_name(
    connection: Connection,
    wg_id: UUID,
    pull: tuple[str, int] | None,
    own: tuple[int, str],
    aliases: Sequence[tuple[int, str]],
) -> Sequence[tuple[int, str]]:
    """The other tags of the pull request `pull` beside its `own` one: `aliases`, and those it is registered under by a
    former name of its repository (`renames.tags`)."""
    if pull is None:
        return aliases
    found = [*aliases, *(at for at in renames.tags(connection, wg_id, pull) if at not in aliases)]
    return [at for at in found if at != own]


def register(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    session_id: str,
    operation_id: str,
    epoch: int,
    tag: str,
    role: str,
    sealed: str,
    now: datetime,
    effects: Effects | None = None,
    pull: tuple[str, int] | None = None,
    core_org: str | None = None,
    aliases: Sequence[tuple[int, str]] = (),
    head: str | None = None,
    count_contained: bool = False,
    pull_id: int | None = None,
) -> bool:
    """Store a device's row (module docstring); True for a replay. `count_contained` (switch `task_todos` on): a new
    task link of a merged pull request queues the count of its repository's release pull requests as the last statement
    (`agent_hub.records.contained.queue_linked`). A new row of a role in `LINKING` links a tag
    nothing links yet to the session's task (`store.new_link`; `effects`: the frames of that link). `pull`, the pull
    request in the clear a device names for a repository of `GET /v1/device/core-repos`, is kept with the row's tag for
    a session of the core organization (`pulls.linked.name`, ADR-1316 D-2) and, for a listed coordinated core
    repository, also writes its task link with a new row, in the same transaction (`pulls.tasks.link_operation`,
    ADR-1137 section 6; `core_org` the organization of `AGENT_HUB_CORE_REPOS_ORG`); a replay writes nothing.
    `aliases`, the tags of the same pull request under the workgroup's other epochs the device holds, mark its links
    with the oldest one (`same.record`, contracts/changes/PR-LINK-SAME.md), for a new row and a replay alike; their
    rows are locked before the audit lock. So do the tags of a `pull` whose repository was renamed
    (`renames.tags`). `head`, the head of `pull` (the route passes it only while `pull_records_all_repositories` is on
    and only for the roles of `outside.NOTED`): `pull` may then name a repository of any organization; a new row writes
    the task link of a listed core repository as before, else the row of `hub.pull_record_pull` of a repository the
    session's organization does not list (`agent_hub.records.outside.note`), under the audit lock; a replay writes
    nothing. `pull_id`, GitHub's ID of the pull request of a creation or adoption (absent from an older device), is kept
    with the task link (`tasks.link_operation`), so a later incarnation of the repository does not inherit the creation
    by that ID, apart from the gaps the addendum of 2026-12-31 to ADR-695 names."""
    session = _session(connection, view, device, session_id, epoch)
    aliases = _under_every_name(connection, session.wg_id, pull, (epoch, tag), aliases)
    operation = connection.execute(
        "SELECT session_id, type, state, COALESCE(finished_at, created_at) FROM hub.operation WHERE id = %s",
        (operation_id,),
    ).fetchone()
    if operation is None or operation[2] in UNFINISHED:
        raise HubError("not_found")
    if operation[0] != session.session_id or operation[2] != "succeeded":
        raise _invalid("/operation_id")
    if role not in ROLES.get(operation[1], frozenset()):
        raise _invalid("/role")
    if pull is not None and head is None:
        tasks.check_pull(core_org, session.org_id)  # another organization's row stays opaque (ADR-650)
    # the insert holds the task's row `FOR KEY SHARE` (its foreign key) while it waits for the audit lock below: the
    # writers of the task lock the row `FOR NO KEY UPDATE` (`sessions.taskstate.ROW_LOCK`), which never conflicts with
    # that share, so a writer that holds the audit lock and then locks the task never waits for this insert (the
    # deadlocks of 2026-12-17). The insert stays before the audit lock: a board move holds its tasks' rows `FOR UPDATE`
    # (it changes `rank`, a key) and takes the audit lock after them, so an insert under the audit lock would wait for
    # such a move while the move waited for the audit lock.
    stored = connection.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
        (operation_id, session.wg_id, epoch, tag, session.task_id, session.session_id, role, sealed, operation[3], now),
    ).fetchone()
    raised = (
        stored is None and role == "created" and _raise(connection, session, operation_id, [(epoch, tag), *aliases])
    )
    if stored is None and not raised:
        row = (epoch, tag, role)
        _replay(connection, session, device, operation_id, row, aliases=aliases, now=now, effects=effects)
        return True
    # the rows of the pull request's links are locked before the audit lock (the lock order of the link writers,
    # `watch._reread`); under the audit lock only the link this request inserted is marked (`same.join`, the row the
    # insert holds) or another session's link locked here is taken over (`store.take_adopted`), no other is locked
    links: same.Recorded | None = None
    if aliases:
        links = same.marked(connection, session.wg_id, [(epoch, tag), *aliases])
    elif role in LINKING:
        links = same.group(connection, session.wg_id, (epoch, tag))
    # the audit lock before the link: the link of a working role takes its task's lock and the repository's lock
    # (migration `20261214231556_core_pull_claimed`, its lock order), which a close or reopen of the task takes after
    # the audit lock - holding them while waiting for the audit lock would close a cycle with it
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    core = core_org is not None and str(session.org_id) == core_org
    task_linked = False
    if pull is not None:
        task_linked = _pull_rows(
            connection,
            session,
            operation_id=operation_id,
            role=role,
            pull=pull,
            head=head,
            core=core,
            at=operation[3],
            now=now,
            pull_id=pull_id,
            row_id=uuid7(int(now.timestamp() * 1000)) if raised else None,
        )
        if head is not None and effects is not None:
            outside_hold.tell(connection, effects)  # a new head ends the hold of the one before
    _audit(
        connection,
        at=now,
        actor=("device", device),
        org_wg=(session.org_id, session.wg_id),
        task_id=session.task_id,
        tag=tag,
        epoch=epoch,
        role=role,
        session_id=session.session_id,
        device_id=device,
    )
    tags = [(epoch, tag), *aliases]
    alone = not _link(
        connection,
        session,
        device,
        tags,
        role=role,
        sealed=sealed,
        now=now,
        effects=effects,
        links=links,
        raised=raised,
    )
    if count_contained and task_linked and pull is not None:
        # after every other row of the task, the pull request and the link; before the names lock below, as a delivery's
        # hand-off writes its queue row in its handler before `linked.from_delivery` takes the names lock
        contained.queue_linked(connection, session.org_id, pull, now)
    if pull is not None and core:
        # the pull request of the tag in the clear, whatever repository (ADR-1316 D-2): a link of it leaves the open
        # list once it ended, also after its task closed (`agent_hub.pulls.linked`). Only for a session of the core
        # organization, as `pulls.linked` takes a device's name ("Naming"): another organization's `pull` with a head
        # (`outside.note`) names nothing for it. Last, after every other lock of
        # this request, in the one order of both lock lists (`agent_hub.contexts.same`: the workgroup's lock, the link
        # rows, the audit lock; `agent_hub.pulls.linked`, "Locks": the link rows, the audit lock, the claim lock, the
        # names lock, the naming rows): the workgroup's lock and the link rows (`same.marked`) and the audit lock are
        # taken above, `same.join` (`_link`) updates only the link this request inserted and `_mark` takes the audit
        # lock it holds already, so the names lock (`linked.lock_names`) is the last lock and no writer that holds it
        # waits for one of them - a member's `pr name` takes its link rows and the audit lock before the names lock,
        # `pr same` and `POST /v1/device/pr-links` never take the names lock, and the job `pulls.linked` takes no link
        # row without `SKIP LOCKED` and no audit or workgroup lock. After the link's insert as well: that insert may
        # wait for a link of the same tag another transaction inserted and has not committed, which takes the names
        # lock after its own insert - holding the names lock while waiting for that insert would close a cycle with it
        named = linked.name(
            connection,
            link=(session.wg_id, epoch, tag),
            org_id=session.org_id,
            pull=pull,
            source="device",
            by=session.session_id,
            now=now,
        )
        alone = alone and named != "named"
    if effects is not None:
        alone = alone and not task_linked
        effects.signal(INVOLVED_SIGNAL, wg_id=session.wg_id, epoch=epoch, tag=tag, alone=int(alone))
    return False


def _link(
    connection: Connection,
    session: store.SessionRow,
    device: UUID,
    tags: Sequence[tuple[int, str]],
    *,
    role: str,
    sealed: str,
    now: datetime,
    effects: Effects | None,
    links: same.Recorded | None,
    raised: bool,
) -> bool:
    """The link of a new row of `register` under the audit lock: a role in `LINKING` links the tag of the request (the
    first of `tags`, its aliases after it) nothing links yet to the session's task, a `created` one takes over the link
    of a session that did not create it - its own, sealed as adopted until now, gets the body of this row (`raised`:
    the row itself was that adoption; `_creation`) -, and with `links` (the pull request's links `same.marked` or
    `same.group` locked) a new link is marked with their oldest one and each changed mark audited. Whether it may have
    changed a link: a role in `LINKING`, or a changed mark."""
    key = tags[0]
    inserted = False
    if role in LINKING:
        # a pull request the task works on that nothing links yet: the row's body (bound to the task and the session
        # as a device's link) becomes the task's link, so the conflict watch assigns it (ADR-608 amendment 2026-12-12)
        inserted = store.new_link(
            connection, session, device, epoch=key[0], tag=key[1], sealed=sealed, now=now, effects=effects
        )
        if not inserted and role == "created":
            _creation(
                connection,
                session,
                device,
                tags if links is None else links.every(tags),
                sealed=sealed,
                now=now,
                effects=effects,
                raised=raised,
            )
    if links is not None:
        _joined = same.join(connection, session.wg_id, key, links) if inserted else []
        # one `pr.same` row per link whose mark the request changed in the end (`same.net`)
        changes = same.net(connection, session.wg_id, links, links.held | {key})
        _mark(connection, session, device, changes, now=now)
        return role in LINKING or bool(changes)
    return role in LINKING


def _creation(
    connection: Connection,
    session: store.SessionRow,
    device: UUID,
    tags: Sequence[tuple[int, str]],
    *,
    sealed: str,
    now: datetime,
    effects: Effects | None,
    raised: bool,
) -> None:
    """What a new `created` row does to the link of the first of `tags`, all tags of the pull request the request names
    or holds (`same.Recorded.every`): see `_link`. Nothing where the row came after the session adopted a newer pull
    request of the same number, in a repository made anew under the name (`store.created`)."""
    connection.execute(store.NO_JIT)  # the estimates of the reads below grow with the tags
    if not store.created(connection, session, tags):
        return
    taken = store.take_adopted(connection, session, device, tags=tags, sealed=sealed, now=now, effects=effects)
    if not taken and (raised or store.adopted(connection, session, tags)):
        epoch, tag = tags[0]
        store.reseal(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects)


def _raise(
    connection: Connection, session: store.SessionRow, operation_id: str, tags: Sequence[tuple[int, str]]
) -> bool:
    """Give the session's own `adopted` row of the operation, of the pull request one of `tags` names, the role
    `created` (module docstring); False when there is no such row, also when another request raised it first."""
    return (
        connection.execute(
            "UPDATE hub.pr_involvement SET role = 'created' WHERE id = %s AND session_id = %s AND role = 'adopted'"
            " AND (epoch, tag) IN (SELECT * FROM unnest(%s::integer[], %s::text[])) RETURNING id",
            (operation_id, session.session_id, [tag[0] for tag in tags], [tag[1] for tag in tags]),
        ).fetchone()
        is not None
    )


def _replay(
    connection: Connection,
    session: store.SessionRow,
    device: UUID,
    operation_id: str,
    row: tuple[int, str, str],
    *,
    aliases: Sequence[tuple[int, str]],
    now: datetime,
    effects: Effects | None,
) -> None:
    """A replay of the stored row of `operation_id` (`register`): the same session, role and pull request (the epoch and
    tag of `row`, or one of `aliases`: the row keeps the tag it was stored with after a rotation of the key), else
    `id_conflict`; it writes nothing but the marks of `aliases` that changed (`same.record`), and only
    then it begins the pass of the links: they have fewer rows and other figures."""
    epoch, tag, role = row
    tags = [(epoch, tag), *aliases]
    found = cast(tuple[Any, ...], _find(connection, operation_id))
    if found[2] != session.session_id or not any(_same(found, *one, role) for one in tags):
        raise HubError("id_conflict")
    changes = same.record(connection, session.wg_id, tags) if aliases else []
    if changes:
        _mark(connection, session, device, changes, now=now)
        if effects is not None:
            effects.signal(INVOLVED_SIGNAL, wg_id=session.wg_id, epoch=epoch, tag=tag, alone=0)
    else:
        recorder.unchanged()


def _pull_rows(
    connection: Connection,
    session: store.SessionRow,
    *,
    operation_id: str,
    role: str,
    pull: tuple[str, int],
    head: str | None,
    core: bool,
    at: datetime,
    now: datetime,
    pull_id: int | None = None,
    row_id: str | None = None,
) -> bool:
    """The clear rows a new involvement row with `pull` writes, under the audit lock (`register`): the task link of a
    core repository (`tasks.link_operation`, which writes none for a repository the hub does not list); with `head`,
    for a repository the session's organization does not list at all, the row of `hub.pull_record_pull` instead
    (`outside.note`), and the task link only for a session of the core organization (`core`, as `tasks.check_pull`
    asks without a head). A repository listed only for the overview gets neither: its review comments decide. True
    when it wrote a task link."""
    listed = None if head is None else outside.listed(connection, session.org_id, pull[0])
    if head is not None and listed is None:
        outside.note(
            connection,
            org=session.org_id,
            wg=session.wg_id,
            task=session.task_id,
            pull=pull,
            head=head,
            at=at,
            now=now,
            by=UUID(operation_id),
        )
        return False
    if head is None or (listed and core):
        return tasks.link_operation(
            connection,
            org_id=session.org_id,
            task_id=session.task_id,
            session_id=session.session_id,
            operation_id=operation_id,
            role=role,
            at=at,
            pull=pull,
            pull_id=pull_id,
            row_id=row_id,
        )
    return False


def _mark(
    connection: Connection,
    session: store.SessionRow,
    device: UUID,
    changes: Sequence[same.Change],
    *,
    now: datetime,
) -> None:
    """The audit rows `pr.same` of the links `same.record` marked, under the audit lock, which is taken after the rows
    of the links (`register`)."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    actor = same.Actor("device", device, session.org_id, session_id=session.session_id, device_id=device)
    same.audit(connection, session.wg_id, actor, changes, now=now)


def ask(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    row_id: str,
    epoch: int,
    tag: str,
    sealed: str,
    task_id: str,
    role: str,
    now: datetime,
) -> tuple[bool, dict[str, Any]]:
    """Store a person's row (module docstring): `(created, pr_involvement_row)`."""
    task = connection.execute("SELECT wg_id, org_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if task is None or task[0] != wg_id:
        raise _invalid("/task_id")
    current = cast(
        tuple[int | None],
        connection.execute(
            "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s", (wg_id,)
        ).fetchone(),
    )
    if current[0] != epoch:
        raise HubError("epoch_stale")
    if connection.execute("SELECT 1 FROM hub.operation WHERE id = %s", (row_id,)).fetchone() is not None:
        raise _invalid("/id")  # the ID of an operation belongs to the device's row of that operation
    stored = connection.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING {_COLUMNS}",
        (row_id, wg_id, epoch, tag, task_id, user, role, sealed, now, now),
    ).fetchone()
    if stored is None:
        found = cast(tuple[Any, ...], _find(connection, row_id))
        if str(found[1]) != task_id or found[3] != user or not _same(found, epoch, tag, role):
            raise HubError("id_conflict")
        recorder.unchanged()
        return False, row_json(found)
    _audit(
        connection,
        at=now,
        actor=("user", user),
        org_wg=(task[1], wg_id),
        task_id=stored[1],
        tag=tag,
        epoch=epoch,
        role=role,
    )
    return True, row_json(stored)


Place = tuple[UUID, int, str]
"""A tag of a workgroup epoch: `(wg_id, epoch, tag)`."""
_ROWS = (
    "SELECT p.wg_id, p.epoch, p.tag, r.* FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
    f" CROSS JOIN LATERAL (SELECT {_COLUMNS.replace('epoch, tag', 'epoch AS row_epoch, tag AS row_tag')}"
    " FROM hub.pr_involvement i WHERE i.wg_id = p.wg_id AND i.epoch = p.epoch AND i.tag = p.tag"
    " ORDER BY i.at, i.id LIMIT %s) r"
)
"""The involvement rows of every named place, oldest first, at most `INVOLVED_MAX + 1` each (`pr_involvement_pull`)."""
_SESSIONS = (
    "SELECT t.id, s.id, s.parent_session_id, s.depth, s.state, s.model_id, s.created_at, s.ended_at,"
    f" {label_sql('s.model_id')}, s.meaning FROM unnest(%s::uuid[]) AS t(id)"
    " CROSS JOIN LATERAL (SELECT id, parent_session_id, depth, state, model_id, created_at, ended_at, meaning"
    " FROM hub.session WHERE task_id = t.id ORDER BY created_at, id LIMIT %s) s"
)
"""The sessions of every listed task, oldest first, at most `SESSIONS_MAX + 1` each (`session_task`)."""


EMPTY: Mapping[str, Any] = {
    "link": None,
    "involved": [],
    "truncated": False,
    "tasks": [],
    "tasks_truncated": False,
}
"""The empty form: neither a link nor a row names the tag (module docstring, "Reading")."""


def session_json(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "session_id": str(row[1]),
        "parent_session_id": None if row[2] is None else str(row[2]),
        "depth": row[3],
        "state": row[4],
        "meaning": served(row[4], row[9]),
        "model_id": row[5],
        "model_label": row[8],
        "created_at": format_time(row[6]),
        "ended_at": None if row[7] is None else format_time(row[7]),
    }


def columns(places: list[Place]) -> tuple[list[UUID], list[int], list[str]]:
    return [place[0] for place in places], [place[1] for place in places], [place[2] for place in places]


def links(connection: Connection, places: list[Place], *, now: datetime, online_seconds: int) -> dict[Place, Any]:
    """The `link` of every place that has one, with its `watch`, `untold` (ADR-608), `auto_merge` (ADR-695 section 10)
    and `obligation` (ADR-1153 decision 8) as the link routes answer them: one statement for the links, one for the
    obligations of all of them, the two watch reads and the stored states once per workgroup. `auto_merge` is what the
    job `contexts.link_states` stored (`store.states`, KONZEPT E-101), absent for a link it has not looked at yet."""
    found: dict[Place, Any] = store.tag_links(connection, places)
    if not found:
        return found
    owed = {
        (str(key[0]), key[1], key[2]): built for key, built in obligations.find_links(connection, list(found)).items()
    }
    by_wg: dict[UUID, list[tuple[int, str]]] = {}
    for wg, epoch, tag in found:
        by_wg.setdefault(wg, []).append((epoch, tag))
    for wg, keys in by_wg.items():
        watched = watch.watches(connection, wg, keys, now=now)
        untold = watch.untold(connection, wg, keys, now=now, online_seconds=online_seconds)
        stored = store.states(connection, wg, keys)
        for key in keys:
            link = found[(wg, *key)]
            link["watch"] = watched.get(key)
            link["untold"] = untold.get(key)
            if "auto_merge" in stored.get(key, {}):
                link["auto_merge"] = stored[key]["auto_merge"]
            built = owed.get((str(wg), *key))
            link["obligation"] = None if built is None else obligations.view(built)
    return found


def read_places(
    connection: Connection, places: list[Place], *, now: datetime, online_seconds: int, named_only: bool = False
) -> dict[Place, dict[str, Any]]:
    """The answer for each place (module docstring), read for all of them at once: one statement each for the links,
    the involvement rows, the tasks and their sessions (plus the link facts of `links`), never one per place or task.
    `named_only`: only the places a link or an involvement row names (the others would answer the empty form)."""
    wanted = list(dict.fromkeys(places))
    if not wanted:
        return {}
    linked_places = links(connection, wanted, now=now, online_seconds=online_seconds)
    rows: dict[Place, list[tuple[Any, ...]]] = {place: [] for place in wanted}
    for row in connection.execute(_ROWS, (*columns(wanted), INVOLVED_MAX + 1)).fetchall():
        rows[(UUID(str(row[0])), int(row[1]), str(row[2]))].append(row[3:])
    # SQL keeps no order across the places' subqueries without an outer ORDER BY: each place's rows by the keys its
    # subquery orders and limits by (`at`, `id`; UUIDs compare as PostgreSQL compares them, byte by byte)
    for listed in rows.values():
        listed.sort(key=lambda row: (row[6], row[0]))
    if named_only:
        wanted = [place for place in wanted if place in linked_places or rows[place]]
    orders: dict[Place, list[UUID]] = {}
    for place in wanted:
        link = linked_places.get(place)
        first = [] if link is None else [UUID(link["task_id"])]
        orders[place] = list(dict.fromkeys(first + [row[1] for row in rows[place][:INVOLVED_MAX]]))
    ids = list(dict.fromkeys(task for order in orders.values() for task in order[:TASKS_MAX]))
    found = (
        {
            row[0]: row
            for row in connection.execute(
                "SELECT id, state, created_at, wg_id FROM hub.task WHERE id = ANY(%s)", (ids,)
            ).fetchall()
        }
        if ids
        else {}
    )
    sessions: dict[UUID, list[tuple[Any, ...]]] = {task: [] for task in found}
    if found:
        for row in connection.execute(_SESSIONS, (list(found), SESSIONS_MAX + 1)).fetchall():
            sessions[row[0]].append(row)
        for listed in sessions.values():
            listed.sort(key=lambda row: (row[6], row[1]))  # each task's sessions by `created_at`, `id`, as `_SESSIONS`
    answers: dict[Place, dict[str, Any]] = {}
    for place in wanted:
        wg_id, order = place[0], orders[place]
        tasks: list[dict[str, Any]] = []
        # only tasks of the workgroup: a row's task lies in it by construction, a task of another one is never shown
        for task in (found[task_id] for task_id in order[:TASKS_MAX] if task_id in found):
            if task[3] != wg_id:
                continue
            listed = sessions[task[0]]
            tasks.append(
                {
                    "task_id": str(task[0]),
                    "state": task[1],
                    "created_at": format_time(task[2]),
                    "sessions": [session_json(row) for row in listed[:SESSIONS_MAX]],
                    "sessions_truncated": len(listed) > SESSIONS_MAX,
                }
            )
        answers[place] = {
            "link": linked_places.get(place),
            "involved": [row_json(row) for row in rows[place][:INVOLVED_MAX]],
            "truncated": len(rows[place]) > INVOLVED_MAX,
            "tasks": tasks,
            "tasks_truncated": len(order) > TASKS_MAX,
        }
    return answers


def read(
    connection: Connection, wg_id: UUID, epoch: int, tag: str, *, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """The answer for a tag (module docstring): link, rows and tasks; the empty form when nothing names it. `now` is the
    hub's time, by which the link's `watch` says whether its state is current (`watch.watches`) and its `untold`
    whether it is past the bound of ADR-608 (`watch.untold`, with the devices' `online_seconds`). The one-place case
    of `read_places`."""
    place = (wg_id, epoch, tag)
    return read_places(connection, [place], now=now, online_seconds=online_seconds)[place]
