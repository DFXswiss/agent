"""The read log's rows that wait for their place in the audit chain (ADR-063 section 3, amendments of 2026-12-18 and
2026-12-19; ADR-1191), and the audit rows of the write routes of `ORDERED` and `ROUTES` (ADR-1191 V51 and later).

The first read of a read-log key is recorded before its answer leaves the hub (`agent_hub.http.readlog`). It is
appended to the chain at once when the global audit lock is free (`agent_hub.audit.chain.try_append_audits`). While
another transaction holds that lock - a writer of the chain may hold it until its commit, in production up to 3.6 s
on 2026-12-18 - the read does not wait for it: its prepared row (`chain.prepare`, the acting agent and the placement
already filled in) is stored in `hub.audit_read_wait` in the read's own transaction, which commits before the answer
leaves. So no read leaves without a committed record, and no read waits for a writer of the chain.

The read log's `audit.repeat` rows take the same way (amendment of 2026-12-19, migration
`20261219160000_audit_read_wait_repeat`): a repeat row the sweeper cannot append at once, because the lock is held, is
stored here (`store_repeats`) instead of waiting for the lock or staying in the process's memory. Its detail names its
first row's place: `first_seq` when the first row is in the chain, else `first_wait`, the `id` of the first row that
waits here; a pass turns `first_wait` into `first_seq` when it appends the repeat row (`_placed`), after the first row,
which has the smaller `id`.

`chain` appends waiting rows to the chain under the audit lock, oldest `id` first, at most `BATCH` per pass, and sets
each row's `chained_seq` once (the hub never deletes a row of the table, E-66). It takes the lock only with
`pg_try_advisory_xact_lock`, which answers at once: no statement here waits for the lock, there is no timeout and no
retry loop, and a pass holds the lock for one batch only, so it never holds up a writer of the chain beyond that
batch. The read log's sweeper runs `chain_all` every `agent_hub.http.readlog.SWEEP_SECONDS` in every hub process: pass
after pass while the lock is free; a pass that finds it held ends, and the rows wait, committed, for a later pass of
any process. While writers keep the lock's queue from ever being empty (PostgreSQL hands a released advisory lock
straight to a waiting transaction) no pass gets it: the rows then wait here, counted by `status`, until the queue
empties once - they are never lost, and no request waits for them. Because the rows are read after the lock is held,
two processes never append the same row. A row stored by a process that stopped is appended by any other or the next
one.

A pass reads only the rows whose action this release knows (`_ACTIONS`), and checks each again before it appends it
(`validate_row`, the check of every append). A row of an action this release does not know - stored by a newer
release, before a rollback - stays waiting for a release that knows it; a row whose form this release does not accept,
or a repeat row whose first row will not be appended by this process, is logged, stays waiting and is left out of this
process's later passes (`_skipped`), so neither holds up the rows after it and nothing is marked for good.

A chained first row is the very row the read would have appended at once (`at` the time of the read, the same IDs
and detail); a chained repeat row is the row the sweeper would have appended, with `first_seq` in place of
`first_wait`; only their place in the chain is later, after rows of writers that committed meanwhile.

Seven write routes take the same way for their own audit row (migrations `20261221090500_audit_wait_writes`, ADR-1191
V51, `20261221113000_audit_wait_head_read`, ADR-1778 section 9, `20261226234000_org_unique_name`, ADR-2813,
`20261227044500_audit_wait_installation`, ADR-1191 V52, `20261227090552_core_merge_rule`, ADR-1153,
`20261228161500_org_merge_owner`, ADR-695, and `20261229000500_org_release_branches`, ADR-3800):
`org.pull_overview` of `PUT /v1/orgs/{org}/pull-overview`, `github.head_read_installation` of
`PUT /v1/github-identities/{id}/head-read-installation`, `github.installation` of
`PUT /v1/github-identities/{id}/installation`, `org.unique_name` of `PUT /v1/orgs/{org}/unique-name`,
`org.merge_rule` of `PUT /v1/orgs/{org}/merge-rules`, `org.merge_owner` of `PUT /v1/orgs/{org}/merge-owners`
(locked by the row of one person, or by the organization's lock of a first save) and `org.release_branches` of
`PUT /v1/orgs/{org}/release-branches`: the actions of `ORDERED`, each written with `record` in the
route's own transaction - appended at once while the lock is free, else stored here, committed with the change it
records. Such a row is stored, never appended at once, while a row of the same action and organization still waits
here, so rows the route's own row lock orders reach the chain in that order (the passes append in `id` order). That
lock decides what is ordered: the overview's lock is the organization's setting row and the unique name's the row of
the organization's current name, so the saves of one organization are in the order of their commits; the merge rules'
lock is the row of one repository and base, so the saves of one rule are, and those of two rules only by when each took
its place; the release branches' lock is the organization's one row, like the overview's; the lock of both installation
routes is one company record's `hub.github_app` row, so the writes of one record are, while writes of two different
records (two App identities of one organization) are ordered only by when each took its place, which for two writes at
the same instant may differ from their commit order. Each row carries its own record as its target, so none is lost or
attributed to another. The route then declares its audit deferred (`agent_hub.audit.recorder.deferred`), so the write
log adds no row of its own.

So do the two routes that release one pull request or one task to merge after Review 1 (`MERGE_RELEASE_ROUTES`, the
check widened in migration `20261231233800_merge_after_stored`, ADR-1153, amendment of 2026-12-30) with
`pr.merge_release` and `task.merge_release`; the lock that orders them is the row of the one pull request or task.

The write log's first row of a key (`request.write` of an unchanged save, `request.refused` of a refused one) of the
same routes takes the way of a read's first row (`deferrable_write`): exactly the method and route template of one of
`ROUTES` as the request pipeline writes them into the row's detail from the route it matched, never a path a client
sent.
`agent_hub.http.readlog` stores it in its own transaction, committed before the answer leaves, while the lock is
held; its repeats are counted in its window and their `audit.repeat` row names it as `first_wait` like a read's. The
check of the table admits such a row only with exactly that method and route, and a pass appends one only when it
still names them (`_accepted`). The five routes of a placed CI check (ML-20, `CI_PLACEMENT_ROUTES`, migration
`20261222210500_audit_wait_ci_placement`, whose check keeps everything the launcher's check admits) take the same way
for their write log rows; they write no row of their own (their record is `hub.ci_placement`). Every other route's
write log rows are appended as before.

The orders of the minimal VM launcher take this way too (ADR-2020 section 4, ML-03; the check of the table widened in
migration `20261222201830_launcher_orders`, the index in `20261222201831_audit_wait_open_target`): every row
`device.launcher_order` (the actions of `TARGETED`) - queued by a producer, ended by
`POST /v1/device/launcher/orders/{id}/result` or expired by the job `launcher.expire` - is written with
`record_targeted` in its writer's transaction, and the write log's first rows of the result and the report route
(`LAUNCHER_ROUTES`) wait like those of `ROUTES`. Their order is per order, not per organization (the rows name none): a
row is stored, never appended at once, while a row of the same action and the same target (the order's ID) still
waits here, so the steps of one order reach the chain in the order of their commits (the partial index
`audit_read_wait_open_target`).

The write log's first rows of the two routes of placed work VMs (ML-18, second part; `WORK_PLACEMENT_ROUTES`:
`POST /v1/device/work-placements/report` and `POST /v1/device/work-placements/cancel`, the check widened in migration
`20261222222426_work_placement`) wait the same way; the routes write no audit row of their own (their record is
`hub.work_placement` with its history).

So do the write log's first rows of the four `POST` routes of the guest's own link to the hub (ML-06, first part;
`GUEST_LINK_ROUTES`: `POST /v1/device/guest-links`, `.../end`, `POST /v1/guest/enroll` and `/health`, the check
widened in migration `20261223113814_guest_link`); the routes write no audit row of their own (their record is
`hub.guest_link` with the history of its enrollment).

The write log's first rows of the report of a build of an image and of the operator's order of one (ADR-2020 D-2020-8,
ML-05; `IMAGE_ROUTES`: `POST /v1/device/image-builds/{id}/report` and `POST /v1/platform/image-builds`, the check
widened in migration `20261223114500_vm_images`) wait the same way; the routes write no audit row of their own (their
record is `hub.vm_image_build` and `hub.vm_image` with their history).

So do the rows `pr.release_approval` of a device's update in a production rollout and the write log's first rows of its
report (ADR-1821 section 14; `RELEASE_ROUTE`, migration `20261225105448_release_update`), ordered per release request.

The write log's first rows of the two routes that take one sealed piece of an object (`PIECE_ROUTES`: a checkpoint of
a session and a file attached to a prompt, the check widened in migration `20261225094600_audit_wait_pieces`) wait the
same way: the row of a refused piece, and the row that names every accepted piece of an object in a window when the
sweep that writes it finds the lock held (`agent_hub.audit.pieces.write_ended`). The commit of the object writes its own
row in its transaction as before.

So do the write log's first rows of the central admission of a VM start and of a placed test run's report and cancel
(ADR-1191 V23 and V66; `WORK_START_ROUTES`: `POST /v1/device/work-start`, `POST /v1/device/run-placements/report` and
`.../cancel`, the check widened in migration `20261226103900_audit_wait_work_start`); the routes write no audit row of
their own (their records are `hub.work_start` and `hub.run_placement` with their history). Only the row waits here: a
work start the hub judges takes the lock of the placements alone (`agent_hub.capacity.starts`, "Lock order"), so no
path of it waits for the lock of the chain.

So do the write log's first rows of a device's asks for the answer of a log query (ADR-1191; `LOKI_ROUTE`:
`POST /v1/device/loki/query`, the check widened in migration
`20261227081000_audit_wait_loki`). Only the asks wait here: the admission of a query and its outcome write their
own rows `loki.read` as before.

So do the write log's first rows of a report of the pull request watch (ADR-1191 V17; `PR_WATCH_ROUTE`:
`POST /v1/device/pr-watch`, the check widened in migration `20261227153000_audit_wait_pr_watch`): the row of a report
that audits nothing is stored in the report's own transaction (`agent_hub.http.writelog.append_first`), the row of a
refused one in a transaction of its own as before. The rows `pr.conflict` and `pr.auto_merge` of a report are appended
as before.

So do the write log's first rows of the reads with a body, which write nothing else: the tasks of a pull request
(LISTS-TOOK-PART-MADE; `PR_INVOLVEMENT_ROUTE`: `POST /v1/me/pr-involvement`, the check widened in migration
`20261229040300_audit_wait_pr_involvement`) and the searches of a list (LISTS-VIEWS; `SEARCH_ROUTES`: `POST
/v1/workgroups/{wg}/logs/search`, `POST /v1/me/step-confirmations/search` and `POST /v1/platform/invites/search`, the
check widened in migration `20261230061049_audit_wait_list_search`, and `POST /v1/platform/operations/search`, widened
in migration `20270101103000_audit_wait_operations_search`).

So do those of the question of a device's CI controller for its check runs (ADR-4550; `CI_REPORTS_ROUTE`, the check
widened in migration `20261231083000_ci_creation`); the route writes no audit row of its own (the record of what it
decides is `hub.ci_creation` with its history).

So do those of a device's registration of an operation and of its question for the decision (ADR-5802;
`REGISTRATION_ROUTES`, the check widened in migration `20270102120500_audit_wait_registrations`): a registration
answered `queued` has appended nothing yet, and its request must not wait for the lock it was answered early for. The
row `operation.*` of its decision is appended as before.

So do those of a device's report of its automatic sign-ins (`SIGN_IN_PLACES_ROUTE`, the check widened in migration
`20270102113500_audit_wait_sign_in_places`); the route writes no audit row of its own (what it decides is
`hub.sign_in_place`, `agent_hub.requests.places`).

`status` is what `GET /v1/orgs/{org}/audit/verify` tells of these rows (`agent_hub.audit.verification`): how many wait
and since when, together with the windows of accepted pieces that are over and whose row no sweep has written yet
(`agent_hub.audit.pieces.unwritten`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, LiteralString

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.audit.chain import (
    AUDIT_LOCK,
    AuditRow,
    AuditRowInvalid,
    append_audits,
    prepare,
    try_append_audits,
    validate_row,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

LOG = logging.getLogger("agent_hub.readlog")
Connection = psycopg.Connection[Any]
BATCH = 200
"""Rows appended per pass at most, so the pass's statements stay short (ADR-1191); the rest follow in the next."""
FOUND_BATCH = 1000
"""Ids `chained` asks for per statement (`_FOUND`, by the primary key)."""
REPEAT_ACTION = "audit.repeat"
FIRST_WAIT = "first_wait"
"""The detail key of a waiting repeat row whose first row waits too: that first row's `id` here."""
ORDERED = (
    "org.pull_overview",
    "github.head_read_installation",
    "github.installation",
    "org.unique_name",
    "org.merge_rule",
    "org.merge_owner",
    "org.release_branches",
    "pr.merge_release",
    "task.merge_release",
)
"""The actions of the write routes that write their row with `record` (module docstring)."""
WRITE_LOG = ("request.write", "request.refused")
"""The write log's actions (`agent_hub.http.writelog`) whose first row may wait here, for `ROUTES` only."""
ROUTE = ("PUT", "/v1/orgs/{org}/pull-overview")
"""The overview's route (method and route template, as the request pipeline names them in the write log's detail) whose
write log rows wait here (`deferrable_write`, module docstring)."""
HEAD_READ_ROUTE = ("PUT", "/v1/github-identities/{id}/head-read-installation")
"""The route of `github.head_read_installation` (ADR-1778 section 9), which takes the same way as `ROUTE`."""
INSTALLATION_ROUTE = ("PUT", "/v1/github-identities/{id}/installation")
"""The route of `github.installation` (ADR-1759 section 1, ADR-1191 V52), which takes the same way as `ROUTE`."""
UNIQUE_NAME_ROUTE = ("PUT", "/v1/orgs/{org}/unique-name")
"""The route of `org.unique_name` (ADR-2813), which takes the same way as `ROUTE`."""
MERGE_RULE_ROUTE = ("PUT", "/v1/orgs/{org}/merge-rules")
"""The route of `org.merge_rule` (ADR-1153, amendment of 2026-12-26, migration `20261227090552_core_merge_rule`), which
takes the same way as `ROUTE`."""
MERGE_OWNER_ROUTE = ("PUT", "/v1/orgs/{org}/merge-owners")
"""The route of `org.merge_owner` (ADR-695, addendum of 2026-12-28, migration `20261228161500_org_merge_owner`), which
takes the same way as `ROUTE`."""
RELEASE_BRANCHES_ROUTE = ("PUT", "/v1/orgs/{org}/release-branches")
"""The route of `org.release_branches` (ADR-3800, migration `20261229000500_org_release_branches`), which takes the same
way as `ROUTE`."""
MERGE_RELEASE_ROUTES = (
    ("PUT", "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release"),
    ("PUT", "/v1/tasks/{task}/merge-release"),
)
"""The routes of `pr.merge_release` and `task.merge_release` (ADR-1153, amendment of 2026-12-30, migration
`20261231233800_merge_after_stored`), which take the same way as `ROUTE`."""
TARGETED = ("device.launcher_order", "pr.release_approval")
"""The actions whose rows are written with `record_targeted`, ordered per target (module docstring, ML-03; of the
release approvals only the rows of `agent_hub.release.update`, ADR-1821 section 14)."""
LAUNCHER_ROUTES = (("POST", "/v1/device/launcher/orders/{id}/result"), ("POST", "/v1/device/launcher/report"))
"""The routes of the minimal VM launcher whose write log rows wait here (ADR-2020 section 4, ML-03)."""
CI_PLACEMENT_ROUTES = tuple(
    ("POST", "/v1/device/ci-placements" + suffix) for suffix in ("", "/room", "/poll", "/cancel", "/report")
)
"""The five routes of a placed CI check (ML-20, `agent_hub.ciplace.routes`, migration
`20261222210500_audit_wait_ci_placement`): no row of their own, only their write log rows wait here."""
WORK_PLACEMENT_ROUTES = (("POST", "/v1/device/work-placements/report"), ("POST", "/v1/device/work-placements/cancel"))
"""The routes of placed work VMs whose write log rows wait here (ML-18, second part; `agent_hub.workplace.routes`)."""
GUEST_LINK_ROUTES = (
    ("POST", "/v1/device/guest-links"),
    ("POST", "/v1/device/guest-links/end"),
    ("POST", "/v1/guest/enroll"),
    ("POST", "/v1/guest/health"),
)
"""The routes of the guest's own link to the hub whose write log rows wait here (ML-06, first part;
`agent_hub.guestlink.routes`, migration `20261223113814_guest_link`)."""
IMAGE_ROUTES = (("POST", "/v1/device/image-builds/{id}/report"), ("POST", "/v1/platform/image-builds"))
"""The routes of the images of the VMs whose write log rows wait here (ADR-2020 D-2020-8, ML-05; `agent_hub.images`,
migration `20261223114500_vm_images`)."""
RELEASE_ROUTE = ("POST", "/v1/device/release-update/report")
"""The report of a device's own update, whose write log rows wait here (ADR-1821 section 14,
`agent_hub.release.update`, migration `20261225105448_release_update`)."""
PIECE_ROUTES = (
    ("PUT", "/v1/device/contexts/{object}/chunks/{index}"),
    ("PUT", "/v1/workgroups/{wg}/attachments/{object}/chunks/{index}"),
)
"""The routes that take one sealed piece of an object, whose write log rows wait here (ADR-1191; `agent_hub.contexts`,
`agent_hub.attachments`, migration `20261225094600_audit_wait_pieces`)."""
MEASURING_ROUTES = (
    ("POST", "/v1/device/measuring-jobs/{id}/start"),
    ("POST", "/v1/device/measuring-jobs/{id}/end"),
)
"""The routes of the VMs of a measuring run, whose write log rows wait here (ADR-2852; `agent_hub.measuring.routes`,
migration `20261226221217_audit_wait_measuring`); they write no row of their own."""
WORK_START_ROUTES = (
    ("POST", "/v1/device/work-start"),
    ("POST", "/v1/device/run-placements/report"),
    ("POST", "/v1/device/run-placements/cancel"),
)
"""The central admission of a VM start and the report and cancel of a placed test run, whose write log rows wait here
(ADR-1191 V23 and V66; migration `20261226103900_audit_wait_work_start`)."""
LOKI_ROUTE = ("POST", "/v1/device/loki/query")
"""The route of a log query, whose write log rows - a device's asks for the answer - wait here (ADR-1191,
`agent_hub.loki.routes`, migration `20261227081000_audit_wait_loki`)."""
PR_WATCH_ROUTE = ("POST", "/v1/device/pr-watch")
"""The report of the pull request watch, whose write log rows wait here (ADR-1191 V17,
`agent_hub.contexts.routes.post_pr_watch`, migration `20261227153000_audit_wait_pr_watch`)."""
PR_INVOLVEMENT_ROUTE = ("POST", "/v1/me/pr-involvement")
"""The page of the tasks of a pull request for more tags than an address carries, whose write log rows wait here
(LISTS-TOOK-PART-MADE, `agent_hub.contexts.routes.post_my_pr_involvement`, migration
`20261229040300_audit_wait_pr_involvement`)."""
SEARCH_ROUTES = (
    ("POST", "/v1/workgroups/{wg}/logs/search"),
    ("POST", "/v1/me/step-confirmations/search"),
    ("POST", "/v1/platform/invites/search"),
    ("POST", "/v1/platform/operations/search"),
)
"""The searches of a list by a text in the body, whose write log rows wait here (LISTS-VIEWS, `agent_hub.events.views`,
migrations `20261230061049_audit_wait_list_search` and `20270101103000_audit_wait_operations_search`)."""
CI_REPORTS_ROUTE = ("POST", "/v1/device/github-mirror/{owner}/{name}/ci-reports")
"""The question of a device's CI controller for its check runs, whose write log rows wait here (ADR-4550,
`agent_hub.ghmirror.cireports`, migration `20261231083000_ci_creation`)."""
REGISTRATION_ROUTES = (("POST", "/v1/device/operations"), ("POST", "/v1/device/operations/answer"))
"""The registration of an operation and the question for its decision, whose write log rows wait here (ADR-5802,
`agent_hub.operations.later`, migration `20270102120500_audit_wait_registrations`)."""
SIGN_IN_PLACES_ROUTE = ("POST", "/v1/device/sign-in-places")
"""A device's report of its automatic sign-ins, whose write log rows wait here (05-runner.md section 11.3,
`agent_hub.requests.places`, migration `20270102113500_audit_wait_sign_in_places`)."""
ROUTES = (
    ROUTE,
    HEAD_READ_ROUTE,
    INSTALLATION_ROUTE,
    UNIQUE_NAME_ROUTE,
    MERGE_RULE_ROUTE,
    MERGE_OWNER_ROUTE,
    RELEASE_BRANCHES_ROUTE,
    *MERGE_RELEASE_ROUTES,
    *LAUNCHER_ROUTES,
    *CI_PLACEMENT_ROUTES,
    *WORK_PLACEMENT_ROUTES,
    *GUEST_LINK_ROUTES,
    *IMAGE_ROUTES,
    RELEASE_ROUTE,
    *PIECE_ROUTES,
    *MEASURING_ROUTES,
    *WORK_START_ROUTES,
    LOKI_ROUTE,
    PR_WATCH_ROUTE,
    PR_INVOLVEMENT_ROUTE,
    *SEARCH_ROUTES,
    CI_REPORTS_ROUTE,
    *REGISTRATION_ROUTES,
    SIGN_IN_PLACES_ROUTE,
)
"""Exactly the write routes whose write log rows wait here, method and route template each (their own rows: `ORDERED`
and `TARGETED`; the routes of a placed CI check write none)."""
_ACTIONS = sorted(
    action
    for action in AUDIT_ACTIONS
    if action.startswith("read.") or action in (REPEAT_ACTION, *ORDERED, *TARGETED, *WRITE_LOG)
)
"""The actions this release knows of the rows that wait here: the only ones its passes read."""
_skipped: set[int] = set()
"""The waiting rows of a known action whose form this process does not accept (module docstring)."""
_skipped_lock = threading.Lock()

_COLUMNS: LiteralString = (
    "at, actor_id, actor_kind, action, result, org_id, wg_id, task_id, session_id, device_id, target_kind,"
    " target_id, detail, event_id, agent_id, on_behalf_of"
)
_STORE: LiteralString = (
    f"INSERT INTO hub.audit_read_wait ({_COLUMNS}) VALUES"
    " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id"
)
_CHAINABLE: LiteralString = (
    "chained_seq IS NULL AND action = ANY(%(actions)s) AND id <> ALL(%(skipped)s::bigint[]) AND id <= %(upto)s"
)
_NEWEST: LiteralString = "SELECT max(id) FROM hub.audit_read_wait WHERE chained_seq IS NULL"
UNBOUNDED = 2**63 - 1
"""The `upto` of a single pass: every waiting row."""
_WAITING: LiteralString = f"SELECT EXISTS (SELECT 1 FROM hub.audit_read_wait WHERE {_CHAINABLE})"
_OPEN: LiteralString = f"SELECT id, {_COLUMNS} FROM hub.audit_read_wait WHERE {_CHAINABLE} ORDER BY id LIMIT %(batch)s"
_TRY: LiteralString = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s)"
_CHAINED: LiteralString = (
    "UPDATE hub.audit_read_wait w SET chained_seq = c.seq FROM unnest(%s::bigint[], %s::bigint[]) AS c(id, seq)"
    " WHERE w.id = c.id AND w.chained_seq IS NULL"
)
_FOUND: LiteralString = (
    "SELECT id, chained_seq FROM hub.audit_read_wait WHERE id = ANY(%s::bigint[]) AND chained_seq IS NOT NULL"
)
STATUS_LIMIT = 10_000
"""Waiting rows `status` counts at most: its statement reads at most one more, so its work does not grow with the
backlog (ADR-1191); `more` tells that more wait."""
_STATUS: LiteralString = (
    "SELECT count(*), min(at) FROM (SELECT at FROM hub.audit_read_wait WHERE chained_seq IS NULL"
    " ORDER BY id LIMIT %s) AS w"
)


def _values(row: AuditRow) -> tuple[Any, ...]:
    """The values of `_STORE` for a prepared row."""
    return (
        row.at,
        row.actor_id,
        row.actor_kind,
        row.action,
        row.result,
        row.org_id,
        row.wg_id,
        row.task_id,
        row.session_id,
        row.device_id,
        row.target_kind,
        row.target_id,
        Jsonb(dict(row.detail)),
        row.event_id,
        row.agent_id,
        row.on_behalf_of,
    )


def store(connection: Connection, row: AuditRow) -> int:
    """Store a prepared row (`agent_hub.audit.chain.prepare`) in the caller's transaction; its `id`."""
    found = connection.execute(_STORE, _values(row)).fetchone()
    assert found is not None
    return int(found[0])


@dataclass(frozen=True)
class Waiting:
    """A prepared row stored here to wait for its place, with its `id`; `agent_hub.audit.chain.StoredAudit` is
    an appended one."""

    id: int
    row: AuditRow


_EARLIER: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.audit_read_wait WHERE chained_seq IS NULL AND action = %s AND org_id = %s)"
)
"""A row of the same action and organization that still waits (the partial index `audit_read_wait_open_action`, so
the statement reads no other waiting row however many wait)."""


def deferrable_write(row: AuditRow) -> bool:
    """Whether `row` is a write log row of a route of `ROUTES` (module docstring): `request.write` or `request.refused`
    whose detail names exactly the method and route template of one of them."""
    return row.action in WRITE_LOG and (row.detail.get("method"), row.detail.get("route")) in ROUTES


def record(connection: Connection, row: AuditRow) -> int | None:
    """The audit row of a route of `ORDERED` in the route's transaction (module docstring): appended to the chain when
    the audit lock is free and no earlier row of its action and organization waits, else stored to wait for its place;
    None when appended, else its waiting `id`. No statement here waits for the lock."""
    if row.action not in ORDERED:
        raise ValueError(f"record writes the rows of {ORDERED}, not {row.action}")
    prepared = prepare(row)  # in the request's context: its acting agent (`chain.ACTING_AGENT`)
    earlier = connection.execute(_EARLIER, (prepared.action, prepared.org_id)).fetchone()
    assert earlier is not None
    if not earlier[0] and try_append_audits(connection, [prepared]) is not None:
        return None
    return store(connection, prepared)


_EARLIER_TARGETS: LiteralString = (
    "SELECT DISTINCT target_id FROM hub.audit_read_wait WHERE chained_seq IS NULL AND action = %s"
    " AND target_id = ANY(%s)"
)
"""The targets of `TARGETED` rows that still wait (the partial index `audit_read_wait_open_target`, so the statement
reads no other waiting row however many wait)."""


def record_targeted(connection: Connection, rows: Sequence[AuditRow]) -> list[int]:
    """The rows of one action of `TARGETED` in the writer's transaction (module docstring): the rows whose target has no
    waiting row of that action are appended in one append when the audit lock is free; every other row, and all of them
    while the lock is held, are stored to wait, in their order. The waiting `id`s; empty when all were appended. No
    statement here waits for the lock."""
    if not rows:
        return []
    actions = {row.action for row in rows}
    if len(actions) != 1 or not actions <= set(TARGETED):
        raise ValueError(f"record_targeted writes the rows of one action of {TARGETED}, not {sorted(actions)}")
    prepared = [prepare(row) for row in rows]  # in the writer's context: its acting agent (`chain.ACTING_AGENT`)
    targets = [row.target_id for row in prepared]
    waiting = {found for (found,) in connection.execute(_EARLIER_TARGETS, (prepared[0].action, targets)).fetchall()}
    now = [row for row in prepared if row.target_id not in waiting]
    later = [row for row in prepared if row.target_id in waiting]
    if now and try_append_audits(connection, now) is None:
        later = prepared  # the lock is held: every row waits, in its order
    return [store(connection, row) for row in later]


def _waiting_repeat(row: AuditRow, first_wait: int | None) -> AuditRow:
    """An `audit.repeat` row of the read log as it waits here (module docstring), checked: with `first_wait` its first
    row waits here under that `id`, so the row is checked with that `id` in the place of `first_seq` and kept with
    `first_wait` instead, which a pass turns into the first row's `seq`."""
    if row.action != REPEAT_ACTION:
        raise ValueError(f"store_repeat stores {REPEAT_ACTION} rows, not {row.action}")
    if first_wait is None:
        return prepare(row)
    checked = prepare(replace(row, detail={**row.detail, "first_seq": first_wait}))
    detail = {key: value for key, value in checked.detail.items() if key != "first_seq"}
    return replace(checked, detail={**detail, FIRST_WAIT: first_wait})


def store_repeat(connection: Connection, row: AuditRow, *, first_wait: int | None = None) -> int:
    """Store one `audit.repeat` row of the read log in the caller's transaction (`_waiting_repeat`); its `id`."""
    return store(connection, _waiting_repeat(row, first_wait))


def store_repeats(connection: Connection, rows: Sequence[tuple[AuditRow, int | None]]) -> list[int]:
    """Store `audit.repeat` rows of the read log, each with its `first_wait` or None, in the caller's transaction and
    in their order, with one `executemany` (one round of the pipeline, ADR-1191), every row checked first; their
    `id`s in that order."""
    waiting = [_waiting_repeat(row, first_wait) for row, first_wait in rows]
    if not waiting:
        return []
    found: list[int] = []
    with connection.cursor() as cursor:
        cursor.executemany(_STORE, [_values(row) for row in waiting], returning=True)
        while True:
            record = cursor.fetchone()
            assert record is not None
            found.append(int(record[0]))
            if not cursor.nextset():
                return found


def _row(record: Sequence[Any]) -> AuditRow:
    return AuditRow(
        at=record[1],
        actor_id=record[2],
        actor_kind=record[3],
        action=record[4],
        result=record[5],
        org_id=record[6],
        wg_id=record[7],
        task_id=record[8],
        session_id=record[9],
        device_id=record[10],
        target_kind=record[11],
        target_id=record[12],
        detail=record[13],
        event_id=record[14],
        agent_id=record[15],
        on_behalf_of=record[16],
    )


def skipped(ident: int) -> bool:
    """The waiting row `ident` is left out of this process's passes (`_skipped`): no pass of it appends that row."""
    with _skipped_lock:
        return ident in _skipped


def _skip(ident: int, why: str) -> None:
    """Leave a waiting row out of this process's later passes, logged (module docstring)."""
    LOG.error("read log: the waiting row %d %s; it waits", ident, why)
    with _skipped_lock:
        _skipped.add(ident)


def _accepted(ident: int, row: AuditRow) -> AuditRow | None:
    """`row`, or None when this release does not accept its form (`validate_row`), or when it is a write log row of
    a route outside `ROUTES` (`deferrable_write`): it is logged and left out of this process's later passes."""
    if row.action in WRITE_LOG and not deferrable_write(row):
        _skip(ident, f"is a write log row of no route that waits here ({row.action})")
        return None
    try:
        validate_row(row)
    except AuditRowInvalid as exc:
        _skip(ident, f"does not pass this release's check ({exc})")
        return None
    return row


def _first_wait(row: AuditRow) -> int | None:
    """The `id` of the waiting first row a waiting repeat row names (`FIRST_WAIT`), else None."""
    if row.action != REPEAT_ACTION:
        return None
    found = row.detail.get(FIRST_WAIT)
    return found if isinstance(found, int) and not isinstance(found, bool) else None


def _placed(row: AuditRow, first_seq: int) -> AuditRow:
    """A waiting repeat row with its first row's place: `first_seq` instead of `first_wait`, in the detail's order."""
    detail = {
        ("first_seq" if key == FIRST_WAIT else key): (first_seq if key == FIRST_WAIT else value)
        for key, value in row.detail.items()
    }
    return replace(row, detail=detail)


def _params(batch: int, upto: int) -> dict[str, Any]:
    with _skipped_lock:
        skipped = sorted(_skipped)
    return {"actions": _ACTIONS, "skipped": skipped, "batch": batch, "upto": upto}


def chain(pool: ConnectionPool[Connection], *, batch: int = BATCH, upto: int = UNBOUNDED) -> dict[int, int]:
    """One pass (module docstring) over the waiting rows up to the `id` `upto`: the `id` of every row it appended with
    its chain `seq`; empty when no such row this release can append waits, or while another transaction holds the
    audit lock (`pg_try_advisory_xact_lock` answers at once; the rows wait, committed, for a later pass)."""
    with transaction(pool) as connection:
        waiting = connection.execute(_WAITING, _params(batch, upto)).fetchone()
        if waiting is None or not waiting[0]:
            return {}
        taken = connection.execute(_TRY, (AUDIT_LOCK,)).fetchone()
        if taken is None or taken[0] is not True:
            return {}
        # read after the lock is held: a row another process appended meanwhile is no longer open
        records = connection.execute(_OPEN, _params(batch, upto)).fetchall()
        appended = _appendable(connection, records)
        if not appended:
            return {}
        stored = append_audits(connection, [row for _ident, row in appended])  # the lock is held: no wait
        ids, seqs = [ident for ident, _row in appended], [item.seq for item in stored]
        connection.execute(_CHAINED, (ids, seqs))
        return dict(zip(ids, seqs, strict=True))


def _appendable(connection: Connection, records: Sequence[Sequence[Any]]) -> list[tuple[int, AuditRow]]:
    """The rows of `records` (in `id` order) this pass appends, each with its `id`: a repeat row whose first row waits
    gets that row's `seq` (`_placed`); the pass ends before a repeat row whose first row it appends itself (the next
    pass places it), and a repeat row whose first row it neither appends nor finds in the chain is left out
    (`_skip`)."""
    rows = [(int(record[0]), _row(record)) for record in records]
    firsts = [first for _ident, row in rows if (first := _first_wait(row)) is not None]
    places = {int(ident): int(seq) for ident, seq in connection.execute(_FOUND, (firsts,)).fetchall()} if firsts else {}
    in_pass = {ident for ident, _row in rows}
    found: list[tuple[int, AuditRow]] = []
    for ident, waiting in rows:
        row = waiting
        first = _first_wait(waiting)
        if first is not None:
            if first in places:
                row = _placed(waiting, places[first])
            elif first in in_pass:
                break  # its first row comes first in this pass: the repeat row follows in the next one
            else:
                _skip(ident, f"names a first row {first} this process does not append")
                continue
        accepted = _accepted(ident, row)
        if accepted is not None:
            found.append((ident, accepted))
    return found


def chain_all(pool: ConnectionPool[Connection], *, batch: int = BATCH) -> dict[int, int]:
    """Passes over the rows that waited when it began (`upto`, the newest of them) while the lock is free, until one
    neither appends a row nor leaves a new one out (`_skipped`): every such row this release can append is appended
    while the lock stays free, and the passes end also while new rows keep coming. A pass that finds the lock held
    ends them; nothing here waits for the lock."""
    with transaction(pool) as connection:
        newest = connection.execute(_NEWEST).fetchone()
    if newest is None or newest[0] is None:
        return {}
    found: dict[int, int] = {}
    while True:
        with _skipped_lock:
            left_out = len(_skipped)
        passed = chain(pool, batch=batch, upto=int(newest[0]))
        found.update(passed)
        with _skipped_lock:
            more = len(_skipped) > left_out
        if not passed and not more:
            return found


def chained(pool: ConnectionPool[Connection], ids: Sequence[int]) -> dict[int, int]:
    """The chain `seq` of those of `ids` that some pass appended (any process), read `FOUND_BATCH` ids per statement,
    so each statement stays short however many windows of the read log wait (ADR-1191)."""
    found: dict[int, int] = {}
    for start in range(0, len(ids), FOUND_BATCH):
        with transaction(pool) as connection:
            rows = connection.execute(_FOUND, (list(ids[start : start + FOUND_BATCH]),)).fetchall()
        found.update({int(row[0]): int(row[1]) for row in rows})
    return found


def status(connection: Connection, *, unwritten: tuple[int, datetime | None] = (0, None)) -> dict[str, Any]:
    """`{waiting, more, oldest_at}`: the rows that wait for their place now, counted up to `STATUS_LIMIT` (`more`:
    more wait), and the `at` of the oldest of them by `id` - a read's time, or for a repeat row the end of its window -
    (null when none waits); in the caller's transaction, reading at most `STATUS_LIMIT` + 1 waiting rows by an index
    (`audit_read_wait_open`), never the chained rows. `unwritten` are the committed records whose row is not even
    stored here yet and the time of the oldest of those counted (`agent_hub.audit.pieces.unwritten`): they wait as
    well, so they are counted with these rows. With `more` the time is that of the counted ones alone."""
    found = connection.execute(_STATUS, (STATUS_LIMIT + 1,)).fetchone()
    assert found is not None
    counted = int(found[0]) + unwritten[0]
    times = [at for at in (found[1], unwritten[1]) if at is not None]
    return {
        "waiting": min(counted, STATUS_LIMIT),
        "more": counted > STATUS_LIMIT,
        "oldest_at": format_time(min(times)) if times else None,
    }
