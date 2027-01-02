"""The starts of checks (docs/platform/pull-request-records.md, "The comments end"; migration
`20261223180000_ci_start`).

A member with write rights in the workgroup asks the hub to start the light checks `checks`, at least one, of exactly
`head_sha` of pull request `number` of `repo`, as the comment `/agent-ci run <head sha> <check> ...` of a person with
write access starts them (ADR-889). No start runs a heavy check (ADR-4552): a request without names is `400
request_invalid` (`models.StartRequest`), and one that names a heavy check is refused `unknown_check`: by the hub where
the kept facts of exactly the head name it heavy (`Pull.heavy`, `agent_hub.pulls.leftovers`), else by the controller,
which reads the definition itself. A controller from before ADR-4552 would take such a start, so where the facts are
missing it still may (runbook ci-controller, "Mixed versions"). The rules of the comment
hold: write rights, the current head of the open pull request, never before the head's Review 1, and a newer commit
cancels (the controller ends the checks of a head that is pushed over, `_end_head`). The hub judges what its own
records show (ADR-1137, no GitHub read) and answers at once:

- write rights, or an admin of the organization ("An admin" below; else `403 forbidden` with the right that is missing),
  never an agent acting as a session (`403 mode_needs_instruction`, as for the merge requests);
- the hub keeps the pull request: in a repository listed and coordinated (`PULL`), or in one the organization does not
  list ("A pull request outside the core repositories" below). `404 not_found` answers only a pull request the hub does
  not keep. One it keeps is refused `409 conflict` with what is wrong: `not_coordinated` (the hub reads the repository
  for the overview alone), `no_task` (no task is linked, so no workgroup bears its checks) or `other_workgroup` (it
  belongs to another one, which the answer names as `wg_id` to whoever may read it). Every member of the organization
  reads the kept pull requests anyway, so this tells nobody of one they may not know;
- the pull request is open (`409 conflict` `not_open`), `head_sha` is its head (`not_the_head`, the code of the
  comment command's `ci.order_dropped`), the head's Review 1 counts no defect (`review1_missing`, the code of the
  review rule; while the switch `records_decide` is on only from its review record, while it is off only from its
  comment, `review_source.held`; the head of a release gets no Review 1 and needs none, `RELEASE`), and no member's
  start of the head is open (`duplicate`; one the hub refused before ADR-4463 holds up none it took then,
  "A start of a member beside them").

Each of these refusals after the rights check is audited `pr.ci_start` with result `denied` and the reason
(`Refused`, appended by the route in a transaction of its own, `audit_refusal`); a stored start is audited `requested`.

The CI controller of a device reads the open starts of the workgroups the device is assigned to (`device:wg`,
`DeviceView.assigned`) whose head is still the head of the open pull request in `hub.core_pull` (`open_starts`,
the members' before the hub's own, each oldest first, the members' in turn of the workgroups, at most `DEVICE_SHOWN`
together; `_page`), and ends each once (`end`,
scoped to the same workgroups): `taken` - then it starts the checks exactly as for a comment (the same `pending` of
`agent_runner.ci.controller`) - or `refused` with a reason only it can judge (`CONTROLLER_REASONS`): `unknown_check` (a
name the definition it follows the head with does not hold), `other_workgroup` (the head's checks are borne by another
workgroup than the start's) or `not_from_session` (no session of the platform created the pull request, so nobody bears
its checks). The end is one conditional update of an open row of a
current head, so a start is taken at most once, also across the controller's restarts and between two
controllers; the same end again by the same device answers the same state (a lost answer), any other
is `409 conflict` `ended`. What the hub's records decide needs no controller: an open start whose pull request is no
longer open reads `not_open`, one whose head was pushed over `not_the_head`, one no controller ended within `OPEN_FOR_S`
`expired` (`state_of`); the device list no longer names it, its end is `409 conflict` with that reason, and a new start
of the head may be asked. The job `cistart.ended` (`agent_hub.cistart.jobs`) runs every minute and stores that state as
the end of the start (`end_outdated`), at most 100 starts per run, so none stays open for ever. The hub deletes no row.

The hub orders a start itself when the controller owes a head its light checks (`order`, `agent_hub.cistart.jobs`,
ADR-3419): such a start has no actor (`actor_id` null) and is ended like any other. It orders the light checks of the
base's definition, which only the controller knows, so the device reads it in a list of its own (`automatic`) without
names. It stands in `starts` as well, with the names the hub knows those checks by (`light.PLATFORM`): a controller from
before the list `automatic` reads only `starts` and is updated by hand, so without it the hub's starts would reach none
(2026-12-28). A controller that reads both takes the start once, by its ID, and starts the light checks alone. The
answer to an end says with `automatic` whose start it was, so a controller that saved one with names before that list,
and lost the answer to its end, still learns that it orders the light checks alone.

A start with `rerun` runs named checks of the head that ended again, whatever their end was, as "Re-run jobs" does on
GitHub (ADR-889, amendment of 2026-12-29). It needs the same write rights and the current head of the open pull
request, and differs in three points. It is not refused for a missing Review 1: the checks ran already, and the
controller holds every check of a head without one anyway. A release pull request no task leads (`Pull.led`) counts as
the workgroup's own as well (`RELEASE`): only the controller knows which workgroup bears a head's run, so the device
reads `wg_id` with the start and refuses one of another workgroup. And it is a `duplicate` only of an open rerun of the
head by the same workgroup that names one of its checks. The device reads the reruns in a list of their own (`reruns`),
never in `starts`: a runner or controller from before it would take one and start nothing for a check that failed.

A session's rerun (`BySession`) starts no check for the first time: it is refused `not_ended` when the hub keeps no end
of a named check on the head (`ENDED`), or when the facts name the check heavy: what an earlier controller left there is
no result (ADR-4552). The hub answers so at once from the results it keeps. Such a result only shows
that something reported under the check's name; the controller refuses every rerun, a member's too, that names a heavy
check (`unknown_check`, `agent_runner.ci.controller`). A controller from before that rule would start the
check, so the device reads the sessions' reruns in a list of their own (`session_reruns`) and never in `reruns`: such a
controller, or the runner before it, takes none, and they expire.

**A pull request outside the core repositories** (ADR-4463). One in a repository the organization does not list at all
is judged by the row its task keeps (`hub.pull_record_pull`, `PULL_OUTSIDE`, `KEPT`): its state, its head and the Review
1 record that decides for the head. Its checks are charged to the workgroup whose session created the pull request
(`agent_runner.ci.links`), which the hub knows from the creating device's link; without such a link the hub does not
know it, and the start is taken in the workgroup of the row's task, or in the one an admin of the organization names
(`_borne`). Every start there names its workgroup to the device,
and the controller refuses one that does not bear the checks. An ordinary one and a rerun stand in a list of
their own (`poll_only`), never in `starts` or `reruns`: a controller from before it would start the checks without that
comparison, so it gets no such start, which expires.

Which repositories a CI controller serves only its own configuration says. A controller that reads a start of one it
does not serve reports that (`repository_not_served`, `UNSERVED`), and the start stays open, because another controller
of the workgroup may serve it. The start then reads `unserved`, so the person learns within a poll that nothing may
start and what to do instead, and not only when it expires.

**No start this change admits causes a read of facts at GitHub** (KONZEPT E-93): neither one outside the core
repositories, nor one past the review rule, nor one only the role of the organization lets an admin give
(`ci_start.by_admin`: in a workgroup they hold no write grant in, or in the one they name while the hub knows no
creation). The controller follows no head for it. While its poll does not follow the head by itself it
reports that (`WAITING`, `WAITS`): the start stays open and reads `waiting` until it is taken, and the person learns
what changes it. The device reads those starts in the lists `past_review` and `poll_only` alone, which no controller
from before the rule knows.

**A start of a member beside them.** Such a start may wait for up to an hour, so it holds up nothing the hub took
before it could wait. A start with write rights in the workgroup, and a rerun, is a `duplicate` only of another one
given so (`OPEN_HEAD`, `OPEN_RERUN`); the hub orders its own start of the light checks beside it
(`agent_hub.cistart.jobs`); and on the device's page it takes only places the others leave (`_page`). Both are served:
starts that wait together start each check of a head once, whoever ordered it, and each start keeps its own end and
audit. A start that comes after the check ended may run it again, by the rules of every later start.

**An admin** of the organization starts checks in every workgroup of it that is not archived (`_writable`), and with
`past_review` also those of a head without its Review 1, as an administrator starts a run on GitHub (KONZEPT E-102). It
is asked for explicitly, by the person or an agent that acts as the person (a local agent, the hosted orchestrator,
ADR-1528), never by a session, and it passes over that one rule only: the open pull request, its kept head and the
duplicate stay. A head the hub does not keep is refused `not_the_head` for an admin too, so no start past the rule is
ever stored for a head nobody can judge. The start keeps `past_review` only when the Review 1 was missing, and its audit
row says so (`passed_over`); a start given by the role of the organization alone says `by_admin`. The device reads a
start past the rule in a list of its own (`past_review`) with its workgroup, never in `starts`: a controller from before
it would take the start and hold its checks for the Review 1. When the controller sees the pull request closed, or with
another head, or cannot say after a restart that it never was, before the hub confirmed such a start to it, it ends the
start for good (`PULL_LEFT`, `END_LEFT`), also when the pull request is back by then: closing ends what was passed over.
A start that is `taken` already keeps that end, and the controller releases nothing for it any more. The review itself
stays missing for Ready and the merge.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.pulls import leftovers, result_rows, review_source
from agent_hub.records import outside

from .age import TAKEN
from .models import EndRequest

Connection = psycopg.Connection[Any]
AUDIT = "pr.ci_start"
READ_AUDIT = "read.workgroup.ci_starts"
OPEN_FOR_S = 3600
"""How long a start stays open for the controllers; older open ones are `expired` (module docstring)."""
SHOWN = 20
"""The starts of a pull request one page of a person's read answers without `limit`, newest first; `cut` says when older
ones follow (`before`)."""
SHOWN_MAX = 50
"""The most starts one page of a person's read answers (`limit`)."""
STARTS_TOTAL_MAX = 10_000
"""The starts of a pull request the `total` of a page counts at most, so the count reads at most this many entries of
one index and one more, whatever the pull request holds; that one more says "more than `STARTS_TOTAL_MAX`"."""
DEVICE_SHOWN = 20
"""The most entries the device's read answers in its six lists; `cut` says when more starts are open. It travels to
the controller on one line of the runner's socket (`agent_runner.ci.link.LINE_MAX`, 65536 bytes), so it must always fit:
one start is at most about 1250 bytes as JSON (the ID 36, in the lists that name it the workgroup 36, the repository
140, the number 10, the head 64, 20 names of at most 40 characters with their quotes and commas 860, the time 24, the
keys and punctuation about 80), so 20 starts are at most about 25 KiB - well below the line with its envelope, while 100
would not fit (`agent_runner.ci.starts.STARTS_MAX` bounds the relay the same way)."""
DEVICE_READ = 100
"""The most open starts of one kind (`OPEN_OF_WGS`) one read of the device looks at to fill its page (`open_starts`):
the hub's own ones that wait beyond the page take turns in it."""
TURN_S = 300
"""How long the page shows the same ones of the hub's own waiting starts while their number stays the same: a few polls
of the controller. So ten starts no controller takes hide an eleventh for one turn at most. It is no guarantee for every
number: with many waiting at once, or few places beside the members' starts, one may still expire unseen; the hub then
orders it again."""
HUB_REASONS = (
    "not_coordinated",
    "no_task",
    "other_workgroup",
    "not_open",
    "not_the_head",
    "review1_missing",
    "unknown_check",
    "duplicate",
)
"""The reasons the hub judges from its own records (`409 conflict`), in their order; a session's rerun has `not_ended`
as well, also in place of `unknown_check`, and for it the first three stay `404 not_found`: its task's own pull requests
alone concern it."""
PULL_LEFT = "pull_request_left"
"""The controller saw the pull request of a start past the review rule closed, or with another head, or restarted before
the start was confirmed to it (`END_LEFT`)."""
CONTROLLER_REASONS = ("unknown_check", "other_workgroup", "not_from_session", PULL_LEFT)
"""The reasons the controller judges and ends a start with (`EndRequest.reason`, the table's `CHECK`)."""
NOT_SERVED = "repository_not_served"
"""What a controller reports of a start whose repository it does not serve; it ends nothing (`UNSERVED`)."""
WAITING = ("head_not_synced",)
"""What a controller reports a start waits for (module docstring); it ends nothing (`WAITS`)."""
DERIVED = ("not_open", "not_the_head", "expired")
"""The states the hub decides from its own records: an open start reads one at once (`state_of`), and the job
`cistart.ended` stores it as the end of the start (`end_outdated`)."""
COLUMNS = "id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at, ended_at, device_id"
S_COLUMNS = ", ".join(f"s.{name}" for name in COLUMNS.split(", "))
OUTSIDE_STATE = "CASE WHEN q.state IN ('closed', 'merged') THEN q.state ELSE 'open' END"
"""The state of a pull request outside the core repositories (`hub.pull_record_pull`): open until a read of GitHub or an
operation of the platform closed or merged it."""
KEPT = (
    "(SELECT c.state, c.head_sha FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id AND c.number = s.number"
    " WHERE r.org_id = s.org_id AND r.full_name = s.repo AND r.unlisted_at IS NULL AND r.coordinated"
    f" UNION ALL SELECT {OUTSIDE_STATE}, q.head_sha FROM hub.pull_record_pull q"
    " WHERE q.org_id = s.org_id AND q.repo = s.repo AND q.number = s.number AND NOT EXISTS (SELECT 1"
    " FROM hub.core_repo r WHERE r.org_id = s.org_id AND r.full_name = s.repo AND r.unlisted_at IS NULL))"
)
"""The state and head the hub keeps of the pull request of a start `s` (ADR-1137), by the unique indexes
`core_repo_listed_name`, `core_pull (repo_id, number)` and `pull_record_pull_key`: the reader's row of a coordinated
repository, else the row of a pull request in a repository the organization does not list at all (ADR-4463). None for
one the hub reads only for the overview (`coordinated` false, ADR-1516 section 2), so such a start reads `not_open`."""
_JOINS = (
    " LEFT JOIN hub.core_repo r ON r.org_id = s.org_id AND r.full_name = s.repo AND r.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull c ON c.repo_id = r.id AND r.coordinated AND c.number = s.number"
    " LEFT JOIN hub.pull_record_pull q ON r.id IS NULL AND q.org_id = s.org_id AND q.repo = s.repo"
    " AND q.number = s.number"
    f" JOIN LATERAL (SELECT CASE WHEN q.id IS NULL THEN c.state ELSE {OUTSIDE_STATE} END AS state,"
    " coalesce(c.head_sha, q.head_sha) AS head_sha) p ON "
)
"""`KEPT` beside many starts, as joins: the planner chooses for them all how it reads the tables."""
FACTS = _JOINS + "true"
"""The facts beside a start of any state; both are null for a pull request the hub does not keep."""
CURRENT = _JOINS + "p.state = 'open' AND p.head_sha = s.head_sha"
"""Only a start whose head is the head of the open pull request (the device's read)."""
RELEASE = (
    "coalesce(p.release AND (p.head, p.base) IN (('develop', 'staging'), ('staging', 'main'))"
    " AND f.facts ->> 'fork' IS DISTINCT FROM 'true'"
    " AND (f.facts ->> 'fork' = 'false' OR o.head_sha = p.head_sha), false)"
)
"""Whether the pull request is a release of the repository's own branches, `develop` -> `staging` or `staging` ->
`main`: its head counts as reviewed (ADR-1929 point 4, as in `agent_runner.ci.controller`). The branch is proven as
`release.review_page` proves it: the facts say it is no fork's, or the repository's own branch stands at the head."""
PULL = {
    records: "SELECT p.state, p.head_sha, p.review1_result, p.review1_head_sha, EXISTS (SELECT 1"
    " FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = r.id"
    " AND ct.number = p.number AND t.wg_id = %(wg)s), "
    + review_source.held(1, records)
    + f", {RELEASE}"
    + ", EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = r.id AND ct.number = p.number)"
    + ", (SELECT t.wg_id FROM hub.core_pull_task ct JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = r.id"
    " AND ct.number = p.number ORDER BY ct.role = 'created' DESC, t.id LIMIT 1)"
    + f", CASE WHEN f.head_sha = p.head_sha THEN f.facts -> '{leftovers.KEY}' END, {result_rows.KEPT}"
    + " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.core_branch o ON o.repo_id = r.id AND o.name = p.head AND o.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
    for records in (False, True)
}
"""The hub reader's facts of a pull request of the organization's repository (ADR-1137), as `merging.requests.PULL`
reads them, with the head's Review 1 and whether a review row of the source the switch `records_decide` names holds it
(`review_source.held`: a review record while on, a comment while off) and whether it is a release (`RELEASE`)
and linked to a task of any workgroup, the workgroup of such a task, first of one that created it, and the heavy checks
the facts of exactly this head name (`leftovers.KEY`), and whether its whole change is result rows of test runs, which
owe no Review 1 (`result_rows.KEPT`): no row for a repository of another organization, one the hub
reads only for the overview (`coordinated` false) or an unknown number."""
PULL_OUTSIDE = {
    records: f"SELECT {OUTSIDE_STATE}, q.head_sha, "
    + (f"(SELECT {outside.BLOCKERS_1} FROM (SELECT q.id, q.head_sha) p) = 0" if records else "false")
    + ", q.wg_id, ARRAY(SELECT DISTINCT by.wg_id FROM hub.pr_link_pull ln JOIN hub.pr_involvement by"
    " ON by.wg_id = ln.wg_id AND by.epoch = ln.epoch AND by.tag = ln.tag WHERE ln.repo = q.repo"
    " AND ln.number = q.number AND ln.org_id = q.org_id AND ln.source = 'device' AND by.role = 'created')"
    " FROM hub.pull_record_pull q WHERE q.org_id = %(org)s AND q.repo = %(repo)s AND q.number = %(number)s"
    f" AND {outside.UNLISTED}"
    for records in (False, True)
}
"""The kept facts of a pull request in a repository the organization does not list (`hub.pull_record_pull`, one row by
its key): state, head, while the switch `records_decide` is on whether the Review 1 record that decides for its head
counts no merge blocker, the workgroup of the row's task, and those whose session created the pull request as their
device's link names it (`agent_hub.automerge.admins.OUTSIDE`, the same rows; a member may name any pull request by hand,
so a member's name proves no creation). While the switch is off the comments decide, which the hub does not read there:
the CI controller holds the head for its own Review 1 (`agent_runner.ci.controller`)."""
OVERVIEW = (
    "SELECT 1 FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND NOT r.coordinated"
)
"""Whether the hub keeps the pull request for the overview alone (`not_coordinated`), read only when nothing else keeps
it."""
OPEN_HEAD = (
    "SELECT wg_id FROM hub.ci_start WHERE org_id = %s AND repo = %s AND number = %s AND head_sha = %s"
    " AND state = 'open' AND created_at > %s AND actor_id IS NOT NULL AND NOT rerun AND (past_review OR NOT %s)"
    " AND (%s OR NOT (past_review OR by_admin) OR (by_admin AND NOT past_review AND wg_id = %s))"
    " LIMIT 1"
)
"""The workgroup of a member's open start of the head, which makes another one a duplicate, also from another workgroup
the pull request is linked to: one head is started once; the hub's own start is none, since it starts
the light checks only, and neither is a rerun, which runs ended checks only, nor, for an admin's start past the review
rule (the third parameter from the end), one the controller holds for the Review 1. For a start with write rights in the
workgroup that passes over nothing (the parameter before the last false) one the hub refused before ADR-4463 is none
either: it may wait for an hour, and the hub took this one before (module docstring, "A start of a member beside them").
The last parameter is NULL but for the start an admin gives in the workgroup they name while no creation is known
(`_borne`), where it is that workgroup: a start given there by the role alone is its repetition and a duplicate, and one
of another workgroup is none, since that one may be in a workgroup that does not bear the checks. One past the review
rule is no repetition of an ordinary start, there as everywhere: it orders its own checks and may wait for an hour."""
OPEN_RERUN = (
    "SELECT wg_id FROM hub.ci_start WHERE org_id = %s AND repo = %s AND number = %s AND head_sha = %s"
    " AND state = 'open' AND created_at > %s AND rerun AND checks && %s::text[] AND wg_id = %s"
    " AND (%s OR NOT by_admin) LIMIT 1"
)
"""An open rerun of the head by the workgroup that names one of the checks, which makes another one of it a duplicate.
One of another workgroup does not: the controller may refuse that one, and it would hold the check up until then. One
given by the role of the organization alone counts only for another such one (the last parameter), as in `OPEN_HEAD`."""
ENDED = (
    "SELECT c.name FROM hub.core_check c WHERE c.repo_id = (SELECT r.id FROM hub.core_repo r WHERE r.org_id = %(org)s"
    " AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated) AND c.head_sha = %(head)s"
    " AND c.kind IN ('status', 'check_run') AND c.name = ANY(%(contexts)s::text[]) AND c.conclusion IS NOT NULL"
)
"""Those of the contexts `agent/<name>` of the named checks that ended on the head: a final commit status or a finished
check run the hub keeps (`hub.core_check`, by its unique index). A heavy check has its context in every setting of the
repository's `statuses`; a light one has none where they are `aggregate`."""
INSERT = (
    "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at,"
    " rerun, past_review, by_admin)"
    f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'open', %s, %s, %s, %s) RETURNING {COLUMNS}"
)
ANCHOR = "SELECT created_at, id FROM hub.ci_start WHERE id = %s AND wg_id = %s AND repo = %s AND number = %s"
"""The place of the page's `before` start in the pull request's starts (the primary key)."""
SHOWN_COLUMNS = f"{S_COLUMNS}, p.state, p.head_sha, s.rerun, s.past_review, s.unserved_by IS NOT NULL, s.waiting"
"""What `view` shows of a start beside `FACTS`."""
OF_PULL = (
    f"SELECT {SHOWN_COLUMNS} FROM hub.ci_start s{FACTS}"
    " WHERE s.wg_id = %s AND s.repo = %s AND s.number = %s ORDER BY s.created_at DESC, s.id DESC LIMIT %s"
)
OF_PULL_BEFORE = (
    f"SELECT {SHOWN_COLUMNS} FROM hub.ci_start s{FACTS}"
    " WHERE s.wg_id = %s AND s.repo = %s AND s.number = %s AND (s.created_at, s.id) < (%s, %s)"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT %s"
)
TOTAL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.ci_start WHERE wg_id = %s AND repo = %s AND number = %s"
    " ORDER BY created_at DESC, id DESC LIMIT %s) AS c"
)
"""The starts of a pull request in the workgroup, counted up to the last parameter: on a vacuumed table at most so many
entries of the index of its pages (`ci_start_newest`), in the index's order; near that bound, on a table not yet
vacuumed, the planner may scan and sort instead."""
ADDED = "(s.past_review OR s.by_admin OR q.id IS NOT NULL)"
"""Whether the hub refused the start `s` before ADR-4463: past the review rule, by the role of the organization alone,
or of a pull request outside the core repositories (`_JOINS`)."""
_RANK = f"CASE WHEN s.actor_id IS NULL THEN 1 WHEN {ADDED} THEN 2 ELSE 0 END"
_TURN = (
    f"CASE WHEN s.actor_id IS NOT NULL THEN row_number() OVER (PARTITION BY s.wg_id, {_RANK}"
    " ORDER BY s.waiting IS NOT NULL OR s.unserved_by IS NOT NULL, s.created_at, s.id) END"
)
OPEN_OF_WGS = (
    f"SELECT {COLUMNS}, rerun, EXISTS (SELECT 1 FROM hub.operation o WHERE o.id = t.id), past_review, outside, by_admin"
    " FROM (SELECT *, row_number() OVER (PARTITION BY rank ORDER BY turn, created_at, id) AS place"
    f" FROM (SELECT s.*, q.id IS NOT NULL AS outside, {_RANK} AS rank, {_TURN} AS turn FROM hub.ci_start s{CURRENT}"
    " WHERE s.wg_id = ANY(%s::uuid[]) AND s.state = 'open' AND s.created_at > %s) u) t"
    " WHERE place <= %s ORDER BY rank, place"
)
"""The open starts of current heads the device reads: the members' first, then the hub's own ones, then those the hub
refused before ADR-4463 (`ADDED`), which `_page` gives the places that are left; of each of the three at most
`DEVICE_READ`, so many of one kind keep no other kind from what the statement reads. The page is `_page`'s: the members'
starts come first there, and `DEVICE_SHOWN` of them fill it alone. The members' and the last ones go
around among the workgroups, the oldest of each first, so a workgroup with many open starts keeps none of another one
from the list; one a controller already said something of (`waiting`, `unserved_by`) stands behind those no controller
has seen. A session's rerun carries the ID of its operation (`create`), which tells it from a member's (the second
column after `COLUMNS`); the last two say whether the pull request is outside the core repositories and whether an admin
gave the start by the role of the organization alone, both of which the hub refused before ADR-4463."""
_OPEN = " WHERE s.id = %s AND s.wg_id = ANY(%s::uuid[]) AND s.state = 'open' AND s.created_at > %s"
_OPEN_CURRENT = f"{_OPEN} AND (SELECT p.state || ' ' || p.head_sha FROM {KEPT} p) = 'open ' || s.head_sha"
"""One open start of a current head in one of the device's workgroups."""
_SET_END = "UPDATE hub.ci_start s SET state = %s, reason = %s, ended_at = %s, device_id = %s, waiting = NULL"
END = f"{_SET_END}{_OPEN_CURRENT} RETURNING {S_COLUMNS}"
"""The one end of an open start of a current head in one of the device's workgroups (module docstring)."""
END_LEFT = f"{_SET_END}{_OPEN} RETURNING {S_COLUMNS}"
"""`END` for `PULL_LEFT`: whatever the hub's records say of the pull request now, so none that comes back finds it."""
WAITS = f"UPDATE hub.ci_start s SET waiting = %s{_OPEN_CURRENT} AND s.waiting IS DISTINCT FROM %s RETURNING {S_COLUMNS}"
"""What the start waits for changed (`WAITING`); it stays open."""
UNSERVED = f"UPDATE hub.ci_start s SET unserved_by = %s{_OPEN_CURRENT} AND s.unserved_by IS NULL RETURNING {S_COLUMNS}"
"""A controller of the device does not serve the repository of the start: the first such report is kept, and the start
stays open for another controller (module docstring)."""
ONE = (
    f"SELECT {S_COLUMNS}, p.state, p.head_sha FROM hub.ci_start s{FACTS} WHERE s.id = %s AND s.wg_id = ANY(%s::uuid[])"
)
OUTDATED = (
    "SELECT s.id FROM hub.ci_start s WHERE s.state = 'open' AND (s.created_at <= %s"
    f" OR (SELECT p.state || ' ' || p.head_sha FROM {KEPT} p) IS DISTINCT FROM 'open ' || s.head_sha)"
    " ORDER BY s.wg_id, s.created_at, s.id LIMIT %s"
)
"""The open starts that read one of `DERIVED` (`state_of`). It walks the index of the open starts (`ci_start_open`) in
its order and stops at the limit; the pull request is a scalar subquery, asked only for a start of the last
`OPEN_FOR_S`, so the planner reads no table whole (ADR-1191)."""
LOCKED = f"SELECT {S_COLUMNS}, p.state, p.head_sha FROM hub.ci_start s{FACTS} WHERE s.id = %s FOR UPDATE OF s"
END_OUTDATED = "UPDATE hub.ci_start SET state = %s, ended_at = %s WHERE id = %s AND state = 'open'"
END_BY_HUB = (
    "UPDATE hub.ci_start SET state = %s, reason = %s, ended_at = %s, by_hub = true, waiting = NULL WHERE id = %s"
)
"""The end of a start by the hub's own CI controller (`end_by_hub`); no device is named."""


@dataclass(frozen=True)
class Pull:
    """The hub reader's facts of a pull request (`PULL`)."""

    state: str
    head_sha: str
    review1_result: str | None
    review1_head_sha: str | None
    linked: bool
    review1_held: bool = False
    """Whether a review row of the head of the source the switch `records_decide` names holds the Review 1 of the
    columns (`review_source.held`); the columns of the other source are history and count for nothing."""
    release: bool = False
    """Whether it is a release of the repository's own branches, whose head needs no Review 1 (`RELEASE`)."""
    led: bool = False
    """Whether a task of any workgroup is linked to it: a release a task leads belongs to that task's workgroups."""
    wg: UUID | None = None
    """The workgroup its checks are started in, as far as the hub knows it; None while no task is linked."""
    heavy: frozenset[str] = frozenset()
    """The contexts `agent/<name>` of the checks the kept facts of the head name heavy (`leftovers.KEY`); empty while
    the hub does not know them, and always outside the core repositories."""
    rows_only: bool = False
    """Whether the whole change of the head is result rows of test runs, which owe no Review 1 (`result_rows.KEPT`);
    always false outside the core repositories."""
    creator_known: bool = True
    """False only outside the core repositories while no device named the session that created the pull request: `wg`
    is then the workgroup of the row's task, which the hub only takes for the one that bears the checks (`_borne`)."""


@dataclass(frozen=True)
class BySession:
    """The session whose operation orders a rerun for its task's owner (`agent_hub.cistart.operations`)."""

    operation: UUID
    session: UUID
    task: UUID


class Refused(HubError):
    """A refusal of a person's start after the rights check, with what its audit row names (`audit_refusal`)."""

    def __init__(
        self,
        reason: str,
        *,
        org: UUID,
        wg: UUID,
        user: UUID,
        checks: int,
        by_admin: bool = False,
        named: UUID | None = None,
    ) -> None:
        """`by_admin`: only the role of the organization let the user ask (`_writable`, and in `create` the workgroup
        an admin named while the hub knows no creation); `named`: the workgroup the
        start belongs in (`other_workgroup`) or whose open start it repeats (`duplicate`), which the answer names."""
        super().__init__("conflict", detail={"reason": reason} | ({} if named is None else {"wg_id": str(named)}))
        self.reason = reason
        self.by_admin = by_admin
        self.org = org
        self.wg = wg
        self.user = user
        self.checks = checks


def pull(
    connection: Connection,
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    records: bool = False,
    beyond: bool = False,
) -> Pull | None:
    """The facts of `repo#number` as the hub keeps them; None when it keeps no such pull request for the organization.
    `records`: whether the switch `records_decide` is on (`Pull.review1_held`). `beyond`: whether the hub keeps pull
    requests outside the core repositories (`outside.on`), whose facts are those of the row (`PULL_OUTSIDE`)."""
    asked = {"org": org, "wg": wg, "repo": repo, "number": number}
    row = connection.execute(PULL[records], asked).fetchone()
    if row is not None:
        linked, held, release, led = (bool(fact) for fact in row[4:8])
        heavy = leftovers.of_facts({leftovers.KEY: row[9]})
        return Pull(str(row[0]), str(row[1]), row[2], row[3], linked, held, release, led, row[8], heavy, bool(row[10]))
    kept = connection.execute(PULL_OUTSIDE[records], asked).fetchone() if beyond else None
    if kept is None:
        return None
    state, head, clean, of_task, creators = kept
    bearers = creators or [of_task]
    return Pull(
        state=str(state),
        head_sha=str(head),
        review1_result="no_defect" if clean else None,
        review1_head_sha=str(head) if clean else None,
        linked=wg in bearers,
        review1_held=clean is True,
        led=True,
        wg=bearers[0],
        creator_known=bool(creators),
    )


def state_of(row: tuple[Any, ...], now: datetime) -> str:
    """The state of a start as the hub reads it (module docstring): a stored end as it is; an open start whose pull
    request (the two columns after `COLUMNS`, `FACTS`) is not open `not_open`, whose head is not the pull request's head
    `not_the_head`, older than `OPEN_FOR_S` `expired`, else `open`."""
    state, created, pull_state, pull_head = row[8], row[10], row[13], row[14]
    if state != "open":
        return str(state)
    if pull_state != "open":
        return "not_open"
    if pull_head != row[5]:
        return "not_the_head"
    if created <= now - timedelta(seconds=OPEN_FOR_S):
        return "expired"
    return "open"


def view(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    """The answer form of one start with its pull request's facts (`SHOWN_COLUMNS`,
    `api/workgroup-ci-starts.response.json`, `state_of`): `past_review` whether an admin passed over a missing Review 1
    with it, `unserved` whether a CI controller reported that it does not serve the repository, `waiting` what the start
    waits for of the controller's poll (`WAITING`; None for `archive_not_synced`, which the first form of
    ADR-4463 stored)."""
    ident, _org, _wg, repo, number, head, checks, actor, _state, reason, created, ended, device = row[:13]
    return {
        "id": str(ident),
        "repo": repo,
        "number": number,
        "head_sha": head,
        "checks": list(checks),
        "rerun": bool(row[15]),
        "past_review": bool(row[16]),
        "unserved": bool(row[17]),
        "waiting": row[18] if row[18] in WAITING else None,
        "actor_id": None if actor is None else str(actor),
        "state": state_of(row, now),
        "reason": reason,
        "created_at": format_time(created),
        "ended_at": None if ended is None else format_time(ended),
        "device_id": None if device is None else str(device),
    }


def _row(
    *,
    now: datetime,
    kind: str,
    actor: UUID | None,
    org: UUID,
    wg: UUID,
    target: str,
    event: str,
    state: str,
    reason: str | None,
    checks: int,
    result: str = "ok",
    by: BySession | None = None,
    passed_over: str | None = None,
    by_admin: bool = False,
) -> AuditRow:
    """One `pr.ci_start` row. No repository or branch name (02-data-model.md section 2.9): the start names them, its
    number and its head. `passed_over`: the rule an admin's start passed over (`review1_missing`); `by_admin`: the
    person asked by the role of the organization alone - without write rights in the workgroup (`_writable`), or in
    the workgroup they named while the hub knows no creation, also where they write there (`create`). Each detail is
    absent otherwise."""
    return AuditRow(
        at=now,
        actor_kind=kind,
        actor_id=actor,
        action=AUDIT,
        result=result,
        org_id=org,
        wg_id=wg,
        device_id=actor if kind == "device" else None,
        task_id=None if by is None else by.task,
        session_id=None if by is None else by.session,
        target_kind="ci_start" if result == "ok" else "workgroup",
        target_id=target,
        detail={"event": event, "state": state, "reason": reason, "checks": checks}
        | ({} if passed_over is None else {"passed_over": passed_over})
        | ({"by_admin": True} if by_admin else {}),
    )


def audit_refusal(connection: Connection, refused: Refused, now: datetime, by: BySession | None = None) -> None:
    """The row of a refused start (`Refused`), in the caller's own transaction: the route's transaction is rolled
    back with the refusal. `by`: the session that asked."""
    append_audit(
        connection,
        _row(
            now=now,
            kind="user",
            actor=refused.user,
            org=refused.org,
            wg=refused.wg,
            target=str(refused.wg),
            event="refused",
            state="refused",
            reason=refused.reason,
            checks=refused.checks,
            result="denied",
            by=by,
            by_admin=refused.by_admin,
        ),
    )


def _lock(connection: Connection, org: UUID, repo: str, number: int) -> None:
    """Serialize the starts of one pull request of an organization, so the duplicate check and the insert see each
    other. The audit lock comes first: every caller writes an audit row next, and the registration of a `ci.rerun`
    (`agent_hub.cistart.operations`) holds it already, so the two locks are always taken in this order."""
    wait_audit_lock(connection)
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 2317))", (f"{org}:{repo}#{number}",)
    )


def _writable(connection: Connection, user: UUID, wg: UUID, *, admin: bool) -> tuple[UUID, bool]:
    """The organization of the workgroup, in which `user` may start checks, and whether only the role of the
    organization lets them: a member with write rights there, or an admin of the organization in every workgroup of it
    that is not archived (ADR-4463, as for the re-run of a workflow run, `agent_hub.workflowruns.target`). `admin`:
    only an admin may (a start past the review rule). Else `403 forbidden` with the right that is missing
    (`wg_write`, `org_admin`), or `wg_archived` for an admin and for a member whose write access only the archive
    blocks; `404 not_found` for an unknown workgroup."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    granted = rights.can(connection, user, rights.WG_WRITE, wg_id=wg)
    if granted and not admin:
        return org, False
    if not rights.can(connection, user, rights.ORG_ADMIN, org_id=org):
        member = not admin and rights.wg_access(connection, wg, user) == rights.WRITE
        blocked = member and rights.wg_archived(connection, wg)
        right = "org_admin" if admin else "wg_archived" if blocked else "wg_write"
        raise HubError("forbidden", detail={"reason": right})
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden", detail={"reason": "wg_archived"})
    return org, not granted


def _readable(connection: Connection, user: UUID, org: UUID, wg: UUID) -> UUID | None:
    """`wg` where `user` may know of it - an admin of the organization, or a reader of that workgroup -, else None."""
    known = rights.can(connection, user, rights.ORG_ADMIN, org_id=org)
    return wg if known or rights.can(connection, user, rights.WG_READ, wg_id=wg) else None


def _not_here(
    connection: Connection, user: UUID, org: UUID, found: Pull | None, asked: Mapping[str, Any]
) -> tuple[str, UUID | None]:
    """Why a person's start of a pull request the named workgroup does not bear is refused (`HUB_REASONS`), and the
    workgroup it belongs in where `user` may know it (`_readable`).
    `404 not_found` for a pull request the hub does not keep at all."""
    if found is None:
        if connection.execute(OVERVIEW, asked).fetchone() is None:
            raise HubError("not_found")
        return "not_coordinated", None
    if found.wg is None:
        return "no_task", None
    return "other_workgroup", _readable(connection, user, org, found.wg)


def _borne(connection: Connection, user: UUID, org: UUID, found: Pull, *, rerun: bool, session: bool) -> bool:
    """Whether a start of the pull request may be given in the workgroup the caller named. That is the one that bears
    its checks as far as the hub knows it (`Pull.linked`), and any for the rerun of a release no task leads, which the
    controller compares with the one that bears the head's run. Outside the core repositories the hub knows the bearer
    only from a device's word of the creating session. Without one the row's task is its guess, and where the controller
    charges another workgroup neither a start there nor one in the guessed workgroup would ever run: an admin of the
    organization then names the workgroup, and the controller compares it as every start there (ADR-4463 point 2). The
    right is asked for itself, since `_writable` says `by_admin` false for an admin who also writes in the workgroup;
    `create` stores such a start as the role's alone all the same, so it is no duplicate for the start of the workgroup
    that bears the checks (`OPEN_HEAD`). Never for the operation of a session (`session`), which has its task's
    workgroup alone."""
    if found.linked or (rerun and found.release and not found.led):
        return True
    return not (session or found.creator_known) and rights.can(connection, user, rights.ORG_ADMIN, org_id=org)


def create(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    head_sha: str,
    checks: list[str],
    now: datetime,
    rerun: bool = False,
    session: bool = False,
    records: bool = False,
    past_review: bool = False,
    beyond: bool = False,
    by: BySession | None = None,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/ci-starts` (`_writable`, module docstring): the stored start, `open`. `records`:
    whether the switch `records_decide` is on (the head's Review 1 counts only from its review record then, from its
    comment otherwise, `Pull.review1_held`). `rerun`: the named checks run again whatever their end was (module
    docstring). `past_review`: an admin's start that a missing Review 1 does not hold (module docstring, "An admin").
    `beyond`: the hub keeps pull requests outside the core repositories (`pull`). `by`: the operation of a session that
    orders the rerun for `user`; its ID is the start's, and only write rights let it. The start is noted by a
    clock nobody sets back before it is stored, so no answer names one past the review rule without its age
    (`TAKEN`)."""
    asked_at = TAKEN.clock()
    if by is not None:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    org, by_admin = _writable(connection, user, wg, admin=past_review)
    if session:
        raise HubError("mode_needs_instruction")
    name = repo_names.present(repo)  # its form the route's model has checked (`models.StartRequest`, `Repo`)
    names = sorted(set(checks))

    def refuse(reason: str, named: UUID | None = None) -> Refused:
        return Refused(reason, org=org, wg=wg, user=user, checks=len(names), by_admin=by_admin, named=named)

    found = pull(connection, org=org, wg=wg, repo=name, number=number, records=records, beyond=beyond)
    # a release no task leads has no workgroup of its own: its rerun is taken, and the controller compares the workgroup
    # with the one that bears the head's run; one a task of another workgroup leads is that workgroup's alone
    if found is None or not _borne(connection, user, org, found, rerun=rerun, session=by is not None):
        if by is not None:
            raise HubError("not_found")
        raise refuse(*_not_here(connection, user, org, found, {"org": org, "repo": name, "number": number}))
    writes = not by_admin
    named = not (found.linked or (rerun and found.release and not found.led))
    if named:
        # only the role of the organization let it pass (`_borne`), also where the admin writes in the workgroup: it is
        # stored and audited so, and never makes the start of the workgroup that bears the checks a duplicate
        by_admin = True
    if found.state != "open":
        raise refuse("not_open")
    if found.head_sha != head_sha:
        raise refuse("not_the_head")
    held = found.review1_held and found.review1_result == "no_defect" and found.review1_head_sha == head_sha
    # a head of result rows alone is owed no Review 1; one given all the same that names a defect still holds
    defect = found.review1_result == "defects" and found.review1_head_sha == head_sha
    missing = not (held or found.release or (found.rows_only and not defect) or rerun)
    if missing and not past_review:
        raise refuse("review1_missing")
    contexts = {f"{leftovers.PREFIX}{check}" for check in names}
    if contexts & found.heavy:  # a controller from before ADR-4552 would run it
        raise refuse("unknown_check" if by is None else "not_ended")
    _lock(connection, org, name, number)
    since = now - timedelta(seconds=OPEN_FOR_S)
    asked: tuple[Any, ...] = (org, name, number, head_sha, since)
    # the ordinary start of the admin who names the workgroup and writes in it is compared as before the mark:
    # a start the role alone gave in another workgroup, which may not bear the checks, is no duplicate; one in
    # this workgroup is the repetition. A rerun is compared by the mark itself (`OPEN_RERUN`)
    beside = by_admin and not (named and writes)
    asked += (names, wg, by_admin) if rerun else (missing, missing or beside, wg if named else None)
    double = connection.execute(OPEN_RERUN if rerun else OPEN_HEAD, asked).fetchone()
    if double is not None:
        raise refuse("duplicate", _readable(connection, user, org, cast(UUID, double[0])))
    if by is not None:
        asked_of = {"org": org, "repo": name, "head": head_sha, "contexts": sorted(contexts)}
        if contexts - {row[0] for row in connection.execute(ENDED, asked_of).fetchall()}:
            raise refuse("not_ended")
    ident = UUID(uuid7(int(now.timestamp() * 1000))) if by is None else by.operation
    TAKEN.note(ident, asked_at)
    values = (ident, org, wg, name, number, head_sha, names, user, now, rerun, missing, by_admin)
    row = cast(tuple[Any, ...], connection.execute(INSERT, values).fetchone())
    append_audit(
        connection,
        _row(
            now=now,
            kind="user",
            actor=user,
            org=org,
            wg=wg,
            target=str(ident),
            event="requested",
            state="open",
            reason=None,
            checks=len(names),
            by=by,
            passed_over="review1_missing" if missing else None,
            by_admin=by_admin,
        ),
    )
    return view((*row, found.state, found.head_sha, rerun, missing, False, None), now)


def insert_owed(owed: str) -> str:
    """The insert of the hub's own start for `order`: `owed` is the statement that finds the one head
    (`org_id, wg_id, full_name, number, head_sha`) while it is owed the start. Both are one statement, so they see the
    same moment, and no push and no withdrawn review comes between them."""
    return (
        "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)"
        " SELECT %(ident)s::uuid, h.org_id, h.wg_id, h.full_name, h.number, h.head_sha, %(checks)s::text[], NULL,"
        f" 'open', %(at)s::timestamptz FROM ({owed}) h RETURNING id"
    )


def order(
    connection: Connection,
    statement: str,
    asked: Mapping[str, Any],
    *,
    org: UUID,
    wg: UUID,
    repo: str,
    number: int,
    checks: Sequence[str],
    now: datetime,
) -> bool:
    """The hub's own start of the light checks of a head the controller owes them (`agent_hub.cistart.jobs`): stored
    `open` without an actor and audited `requested` by the hub, `checks` the names the hub knows them by. `statement`
    (`insert_owed`, with the parameters `asked`) runs once the lock is held, so it sees every start stored before;
    False, and nothing is written or audited, when it finds the head owed none any more."""
    _lock(connection, org, repo, number)
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    values = {**asked, "ident": ident, "checks": sorted(checks), "at": now}
    if connection.execute(statement, values).fetchone() is None:
        return False
    append_audit(
        connection,
        _row(
            now=now,
            kind="hub",
            actor=None,
            org=org,
            wg=wg,
            target=str(ident),
            event="requested",
            state="open",
            reason=None,
            checks=len(checks),
        ),
    )
    return True


def list_starts(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    repo: str,
    number: int,
    now: datetime,
    before: UUID | None = None,
    limit: int = SHOWN,
) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/ci-starts?repo=&number=[&before=][&limit=]` (`wg:read`, or an admin of the organization
    in every workgroup they may start in, `_writable`): one page of the starts of the pull request in the workgroup,
    newest first, at most `limit`, older than the start `before` when it is named; `cut` when older ones follow (the
    next page is `before` the last start of this one); `total` the starts of every page, the same on each, at most
    `STARTS_TOTAL_MAX` + 1, which says "more than `STARTS_TOTAL_MAX`" (`TOTAL`). A `before`
    that names no start of this pull request in the workgroup is `400 request_invalid` at `/before`."""
    if not rights.can(connection, user, rights.WG_READ, wg_id=wg):
        org = rights.wg_org(connection, wg)
        if org is None or rights.wg_archived(connection, wg):
            raise HubError("not_found")
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    name = repo_names.present(repo)
    if before is None:
        rows = connection.execute(OF_PULL, (wg, name, number, limit + 1)).fetchall()
    else:
        anchor = connection.execute(ANCHOR, (before, wg, name, number)).fetchone()
        if anchor is None:
            raise HubError("request_invalid", detail={"pointers": ["/before"]})
        rows = connection.execute(OF_PULL_BEFORE, (wg, name, number, anchor[0], anchor[1], limit + 1)).fetchall()
    counted = cast(tuple[int], connection.execute(TOTAL, (wg, name, number, STARTS_TOTAL_MAX + 1)).fetchone())
    return {"starts": [view(row, now) for row in rows[:limit]], "cut": len(rows) > limit, "total": counted[0]}


def _wgs(found: DeviceView) -> list[str]:
    """The workgroups whose open starts the device's controller reads and ends: those it is assigned to
    (`device:wg`)."""
    return [wg for _org, wg in found.assigned()]


def _page(rows: Sequence[tuple[Any, ...]], now: datetime) -> list[tuple[Any, ...]]:
    """The rows of `OPEN_OF_WGS` one read of the device shows. The members' come first. The hub's own, each of which
    takes two places, fill what they leave, as before ADR-4463; those that ADR admitted (`ADDED`) may wait for an hour,
    so they take the rest, and where both want more than there is, the hub's own keep a half of it and at least one
    start. When more of the hub's own wait than fit, the places go around among them every `TURN_S`, and those on the
    page stay oldest first."""
    members = [row for row in rows if row[7] is not None and not any(row[15:18])]
    own = [row for row in rows if row[7] is None]
    added = rows[len(members) + len(own) :]
    left = max(DEVICE_SHOWN - len(members), 0)
    places = min(left // 2, max(1, left // 4, (left - len(added)) // 2))
    if len(own) > places:
        turn = int(now.timestamp() // TURN_S) * places % len(own)
        turns = sorted((turn + place) % len(own) for place in range(places))  # oldest first, also around the end
        own = [own[index] for index in turns]
    return [*members, *added[: left - 2 * len(own)], *own]


def open_starts(connection: Connection, found: DeviceView, clock: Callable[[], datetime]) -> dict[str, Any]:
    """`GET /v1/device/ci-starts` (module docstring): the open starts of the device's workgroups whose head is the head
    of the open pull request, `{starts: [{id, repo, number, head_sha, checks, created_at}], automatic: [{id, repo,
    number, head_sha, created_at}], reruns: [{id, wg_id, repo, number, head_sha, checks, created_at}], session_reruns,
    past_review, poll_only, cut}`: the members' oldest starts, those with `rerun` in `reruns` and no other list, or,
    when a session asked, in `session_reruns` of the same form and no other list, an admin's past the review rule in
    `past_review` of the same form with `age_ms` (`agent_hub.cistart.age.Taken.age_ms`, read after the starts, so the
    controller needs no clock of its device to tell what came first; None for one this hub process did not take and
    while the hub's wall clock is behind it), and every other one the hub refused before ADR-4463, a rerun as well, in
    `poll_only` of the same form with `rerun`, `outside` (the pull request is outside the core repositories, so the
    controller compares the workgroup) and `by_admin` (an admin gave it for a core repository by the role of the
    organization alone, so the hub judged the workgroup), each in no other list; the page takes the members' first, then
    the hub's own and those of `past_review` and `poll_only` (`_page`). A start of the hub's own stands in both lists
    and takes a place in each, so all six together hold at most `DEVICE_SHOWN` entries and the runner, which bounds them
    the same way, never cuts one from `automatic` alone."""
    wgs = _wgs(found)
    if not wgs:
        empty = ("starts", "automatic", "reruns", "session_reruns", "past_review", "poll_only")
        return {**{name: [] for name in empty}, "cut": False}
    since = clock() - timedelta(seconds=OPEN_FOR_S)
    rows = connection.execute(OPEN_OF_WGS, (wgs, since, DEVICE_READ)).fetchall()
    now = clock()  # after every start of the answer was stored, so no age is too low
    starts: list[dict[str, Any]] = []
    automatic: list[dict[str, Any]] = []
    reruns: list[dict[str, Any]] = []
    by_session: list[dict[str, Any]] = []
    past: list[dict[str, Any]] = []
    polled: list[dict[str, Any]] = []
    of_wgs = (reruns, by_session, past, polled)
    for row in _page(rows, now):
        own = row[7] is None
        listed = len(starts) + len(automatic) + sum(map(len, of_wgs))
        if listed + (2 if own else 1) > DEVICE_SHOWN:
            break
        start = {"id": str(row[0]), "repo": row[3], "number": row[4], "head_sha": row[5]}
        start["created_at"] = format_time(row[10])
        rerun, session, passed, outside, by_admin = row[13:18]
        added = outside or by_admin
        if rerun or passed or added:
            of_wg = {**start, "wg_id": str(row[2]), "checks": list(row[6])}
            if added and not passed:
                # a controller from before `outside` compares no workgroup of a start `by_admin`
                marks = {"rerun": rerun, "by_admin": by_admin and not outside, "outside": outside}
                polled.append({**of_wg, **marks})
            elif passed:
                past.append({**of_wg, "age_ms": TAKEN.age_ms(row[0], row[10], now)})
            else:
                (by_session if session else reruns).append(of_wg)
            continue
        starts.append({**start, "checks": list(row[6])})
        if own:
            automatic.append(start)
    found_wgs = {"reruns": reruns, "session_reruns": by_session, "past_review": past, "poll_only": polled}
    cut = len(rows) > len(starts) + sum(map(len, of_wgs))
    return {"starts": starts, "automatic": automatic, **found_wgs, "cut": cut}


def end(
    connection: Connection, found: DeviceView, device: UUID, start: UUID, body: EndRequest, *, now: datetime
) -> dict[str, Any]:
    """`POST /v1/device/ci-starts/{start}` (module docstring): `{state, automatic}` after the end; `automatic` says
    whether the hub ordered the start itself, on the repeat of an end as well. The reports `NOT_SERVED` and `WAITING`
    end nothing: the state stays `open` (`UNSERVED`, `WAITS`). `PULL_LEFT` ends the start whatever the hub's records say
    of the pull request (`END_LEFT`). A start of a workgroup the device is not
    assigned to is `404 not_found`, as one that does not exist."""
    wgs = _wgs(found)
    since = now - timedelta(seconds=OPEN_FOR_S)
    report = body.reason == NOT_SERVED or body.reason in WAITING
    state = "open" if report else "taken" if body.outcome == "taken" else "refused"
    if body.reason == NOT_SERVED:
        row = connection.execute(UNSERVED, (device, start, wgs, since)).fetchone()
    elif report:
        row = connection.execute(WAITS, (body.reason, start, wgs, since, body.reason)).fetchone()
    else:
        ends = END_LEFT if body.reason == PULL_LEFT else END
        row = connection.execute(ends, (state, body.reason, now, device, start, wgs, since)).fetchone()
    if row is not None:
        append_audit(
            connection,
            _row(
                now=now,
                kind="device",
                actor=device,
                org=cast(UUID, row[1]),
                wg=cast(UUID, row[2]),
                target=str(row[0]),
                event="refused" if report else state,
                state=state,
                reason=body.reason,
                checks=len(row[6]),
            ),
        )
        return {"state": state, "automatic": row[7] is None}
    known = connection.execute(ONE, (start, wgs)).fetchone()
    if known is None:
        raise HubError("not_found")
    current = state_of(known, now)
    if current in DERIVED:
        raise HubError("conflict", detail={"reason": current})
    same = current == "open" if report else (known[8], known[9], known[12]) == (state, body.reason, device)
    if same:
        # the same end again by the same device (a lost answer), or a report the start carries already: nothing changes,
        # nothing is audited
        unchanged()
        return {"state": state, "automatic": known[7] is None}
    raise HubError("conflict", detail={"reason": "ended"})


def end_by_hub(connection: Connection, start: UUID, reason: str | None, now: datetime) -> bool:
    """End one open start of a current head by the hub's own CI controller (`agent_hub.cicontrol`), as `end` does for a
    device's: `taken`, or `refused` with one of `CONTROLLER_REASONS`. False when it is open no longer."""
    row = connection.execute(LOCKED, (start,)).fetchone()
    if row is None or state_of(row, now) != "open":
        return False
    state = "taken" if reason is None else "refused"
    connection.execute(END_BY_HUB, (state, reason, now, start))
    append_audit(
        connection,
        _row(
            now=now,
            kind="hub",
            actor=None,
            org=cast(UUID, row[1]),
            wg=cast(UUID, row[2]),
            target=str(start),
            event=state,
            state=state,
            reason=reason,
            checks=len(row[6]),
        ),
    )
    return True


def outdated(connection: Connection, now: datetime, limit: int) -> list[UUID]:
    """At most `limit` open starts no controller can take any more (`OUTDATED`)."""
    since = now - timedelta(seconds=OPEN_FOR_S)
    return [cast(UUID, row[0]) for row in connection.execute(OUTDATED, (since, limit)).fetchall()]


def end_outdated(connection: Connection, start: UUID, now: datetime) -> str | None:
    """End one open start with the state it reads (`DERIVED`), audited `ended` by the hub; that state, or None when the
    locked row is no longer open or its head is the head of the open pull request again."""
    row = connection.execute(LOCKED, (start,)).fetchone()
    if row is None or row[8] != "open":
        return None
    state = state_of(row, now)
    if state not in DERIVED:
        return None
    connection.execute(END_OUTDATED, (state, now, start))
    append_audit(
        connection,
        _row(
            now=now,
            kind="hub",
            actor=None,
            org=cast(UUID, row[1]),
            wg=cast(UUID, row[2]),
            target=str(start),
            event="ended",
            state=state,
            reason=None,
            checks=len(row[6]),
        ),
    )
    return state
