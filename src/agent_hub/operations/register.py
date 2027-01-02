"""Registration of an operation: `POST /v1/device/operations` (03-api.md sections 8.3, 9; ADR-002, ADR-003, ADR-012).

The runner registers every operation a session requests - also one its local checks rejected - before it executes
anything. The hub never sees parameters: they travel in the encrypted `operation.params` event of the request. One
registration runs in one transaction:

1. `requested_at` lies at most `FUTURE_SKEW` ahead of the hub clock; `device:session`: the session exists
   (`404 not_found`) and runs on the device (`403 forbidden`).
2. The `operation.params` event is checked by the event rules (`agent_hub.events.store.check_events`, author = the
   device) and stored by the last statement of the registration (`send_events`, `_store_params`), so the scope head of
   the workgroup is held for that statement and the commit alone; its header must be of kind `operation.params` and
   name the operation (`ref`), the request's workgroup (`scope_id`), task and session, and the epoch of the dedupe
   tag; the request's task and workgroup must be the session's (`400 request_invalid` with the pointer otherwise). Then
   the global audit lock is taken explicitly: the `operation.params` event gets no audit row of its own (its kind is in
   `agent_hub.audit.eventbatch.BATCHED_KINDS` since the owner decision of 2026-12-15, ADR-063 section 4), and a
   repetition stores nothing, so this explicit lock is what makes every registration hold it before the task row and
   the dedupe slot - the lock order organization row → audit → task → slot → scope head of every registration.
3. Idempotency: the operation row is inserted in state `received` (transition 1, `at` = `requested_at`, by the
   device). An operation ID that exists already is a repetition: with the same content (session, task, workgroup,
   type, `requested_at`, dedupe slot, params event, local check and its error code, the hand-over's `boot_key` and
   `boot_sig`) the original decision is
   answered again with `"replayed": true`, otherwise `409 id_conflict`.
4. The task row is locked (lock order of `agent_hub.sessions.taskstate`). While the task moves off a device short of
   room (ADR-631, no gate since ADR-1284: a release mark of one of its sessions is open, or its main session is
   `stopping` with `device_short` and no person asked to stop it, `session.control` `stop`), the registration is
   refused with
   `503 unavailable` (`detail.reason` `device_short`, `Retry-After`) and nothing is stored: the runner registers it
   again (`agent_hub.capacity.marks.refuse_operation`). After a person's stop operations are accepted. Then the checks
   run in the order of 03-api.md section 8.3; the first that fails decides:
   - H1 the session has not ended (`stopped`/`failed`) and its task is not closed - else `denied` (`rights_denied`);
   - `local_check: "rejected"` - `rejected` with the runner's error code, without H2-H6;
   - H2 the task owner (the actor) has `wg:write` on the workgroup now - else `denied` (`rights_denied`);
   - H2a the GitHub identity (ADR-078 sections 2, 3 and 6 as amended by ADR-636; else `denied` with `rights_denied`):
     `github_identity` names an existing `github` record that the task owner may use in the hub's lenient form
     (`agent_hub.github.identities`: own, or - never in a private organization, ADR-113 - a company record of an org in
     which the owner is an active member, so an older runner cannot act with a company account in a private
     organization either). The person of the turn (`triggered_by`) decides nothing (KONZEPT E-72): a `triggered_by`
     that names no active member only leaves the audit without a person; a `github.*` type without `github_identity`
     (an older runner; the types of `IDENTITY_FREE` act with no identity) is denied while
     the session or the task names an identity or a default of the task's workgroup or org exists, so an old runner
     never acts with another account than the chosen one;
   - H2b the rights profile (ADR-094 section 3; else `denied` with `rights_denied`): the type is allowed by the
     session's effective profile (`agent_hub.profiles.store.effective`: the task's and every snapshot along the chain
     of parents; none = every type; for the main session of a task handled by `orchestrator` also the computed
     built-in `task_orchestrator`, ADR-1012 section 2); for `subagent.request` a `child_profile` resolves in the
     task's workgroup and is within the requesting session's effective profile without that computed profile (the
     ceiling of the children an orchestrator session starts) - or is the built-in `review` and that profile may open or
     change a pull request (`agent_hub.profiles.model.may_start`) -, and is never the built-in `orchestrator` or
     `task_orchestrator` (only the creation of a hosted orchestrator gives the one, to its task, ADR-320 section 3,
     and only a task's handling the other);
   - H3 the type is known (`agent_hub.operations.types`) - else `rejected` (`unknown_type`);
   - H3a the label `ci` (ADR-983, `agent_hub.operations.labels`): a type that sets labels is `rejected` with
     `runner_outdated` when its registration names no `label_ci` or no `person` in it (fail closed: the hub never sees
     the parameters; a device that does not know the code reads `params_invalid`, `agent_hub.compat`), and with
     `label_forbidden` when its facts say the labels name a person to wait for, or would add `ci` while the
     target does not carry it and no defect-free Review 1 names the pull request's current head - before anything is
     forwarded to a device;
   - H3b one review comment of a kind per head (ADR-1145, `agent_hub.operations.reviews`): a type that can write a
     review comment (`github.comment`, `web.request`) is `rejected` with `params_invalid` when its registration names no
     `review_once` and its device announced the feature `review.once` (fail closed, a code an older runner reads; a
     device older than ADR-1145 sends no facts and its comments pass as before, ADR-1145 as amended 2026-12-15), and
     with `review_duplicate` when its facts say it is a
     review whose kind, head, result or the pull request's reviews are not known, or that repeats a review of the same
     kind and head with the same result (`defects`, for Review 2 also `blocks_merge`; a Review 2 of another known
     model is no repetition, an unknown model on either side is one, ADR-1145 as amended 2026-12-19) - before
     anything is forwarded to a device; while the switch `records_decide` is on, a review of a pull request whose review
     the record decides is `rejected` with `params_invalid` (`reviews.ended`, docs/platform/pull-request-records.md,
     "When the comments end"): the record of `review.verdict` takes its place;
   - H3c a release (ADR-695 addendum of 2026-12-14, `agent_hub.operations.releases`): a `github.merge` is `rejected`
     with `runner_outdated` when its registration names no `merge_release` (a device that does not know the code reads
     `rights_denied`, `agent_hub.compat`), and with `merge_release_base` when its base
     or head is a release branch or could not be read - a session merges no release;
   - H3d a session's merge is the hub's merge request (ADR-1905, the owner's decision of 2026-12-21, superseding the
     session refusal of ADR-1433): a `github.merge` whose registration names no `merge_target` is `rejected` with
     `runner_outdated` (a runner before it would merge on the device: fail closed); an accepted one asks the hub's
     merge request of the person the session acts for, the task owner, under that person's grant
     (`agent_hub.merging.requests.for_task`), and answers it as `merge_request` (step 5) - the hub's executor alone
     merges, after it revalidated everything at exactly the pinned head;
   - H3e Ready (WP-29b of ADR-1932, ADR-1939, `agent_hub.operations.readying`): a `github.update_pull_request` without
     `ready_target` is `rejected` with `params_invalid` from a device that announced `ready.hub`, and with
     `runner_outdated` from any other device whose runner is below `policy.GATE_WORK_MINIMUM` (7) or of an unknown
     version (its own Ready rule would take the base's `review2_model`, ADR-1932); from a runner of version 7 or later
     it passes as before (it decides Ready itself with the hub's Review 2 model, so hub and runners may be released in
     any order); one whose target wants a draft out of draft is `rejected` with `rights_denied` and its reason
     (`ready_target: {refused}`) unless the pull request is a link of the session's own task and the hub's own facts of
     exactly its head allow Ready; an accepted one records the hub's `ready` intent, which the hub's writer carries out
     (`agent_hub.prflow.ready`), and answers `ready_target: {accepted: true}`. Decided once with H4c, after H4b;
   - H3f a review record (docs/platform/pull-request-records.md, `agent_hub.operations.review_records`), only while the
     switch `pull_records` is on: a `review.verdict` whose registration names `review_record` is `rejected` with
     `params_invalid` and its reason (`review_record: {refused}`) when the facts break the closed lists and limits, the
     head is not the one the hub keeps, the session's task has no link of the pull request, or a review record of the
     same run exists for the head, and while `finding_classes` and `task_todos` are on when a finding names a to-do to
     open again that is no done to-do of the responsible task (`finding`) or the to-dos would pass the task's limit
     (`open_todos_limit`); the responsible task's row is held with the session's task, both in one statement in the
     order of their IDs (`review_records.responsible`, `agent_hub.records.review.held_tasks`), and when the held row
     of the pull request then names another responsible task the registration is `503 unavailable` with `Retry-After`
     (`errors.busy`), stores nothing and is sent again by the runner; for a repository that is
     no listed, coordinated core repository of the organization (`not_core`; outside the core repositories, while
     `pull_records_all_repositories` is on, a pull request without a row of `hub.pull_record_pull` or a session of
     another task than the row's) or a pull request the hub keeps no row of (`not_kept`) the verdict is accepted as
     without the field and answers that reason, storing nothing; an accepted
     one with a record stores it, its findings and, while both switches are on, the to-dos they open in the list of
     the task responsible for the pull request (step 5, `agent_hub.records.review.store_review`) and answers
     `review_record: {accepted: true}`. The audit row of the decision keeps what H3f decided (`review_record`), which a
     repetition answers. Off, the field is ignored and the registration is decided as before. Decided once
     with H3e, refused after the dedupe slot (H5/H6), so a repeated verdict of the same tag is a `duplicate`;
   - H3g a local CI record (docs/platform/pull-request-records.md, "The local CI record",
     `agent_hub.operations.local_ci_records`), only while the switches `pull_records` and `pull_records_local_ci` are
     on: without `records_decide` a `github.comment` whose registration names `local_ci_record` is never refused for it
     (records in addition: the report's comment counts); an accepted one stores the record when its facts hold, the
     head is the one the hub keeps, the session's task has a link of the pull request and no record of the same session
     and run exists for the head (step 5), and answers `local_ci_record: {accepted: true}`, else the reason it stored
     none (`local_ci_record: {refused}`). With `records_decide` as well the record alone counts for a core repository:
     every reason but `not_core` is `rejected` with `params_invalid`, refused after the dedupe slot like H3f, and a
     stored record answers `local_ci_record: {accepted: true, post: false}`, so the runner posts no comment. The audit
     row of the decision keeps what H3g decided (`local_ci_record`), which a repetition answers. Decided once with H3f;
   - H3h a session's notice record (docs/platform/pull-request-records.md, "Closing and notice records",
     `agent_hub.operations.notice_records`), only while the switches `pull_records` and `pull_records_notice` are on: a
     `github.update_issue` or `github.update_pull_request` whose registration names `notice_record` is `rejected` with
     `params_invalid` and its reason when the facts name neither a close nor a login (`notice_facts`) or the session's
     task has no link of the pull request (`not_worker`); for `not_core` and `not_kept` it is accepted as without the
     field and answers that reason; an accepted one stores the record (step 5) and answers `notice_record: {accepted:
     true}`. H3f (release) decides the `github.comment` of the task of a review a person started
     (`agent_hub.operations.release_records`, `agent_hub.release.review_runs`): the release record its main session
     names in `release_record` is stored as the review's result and answers `release_record: {accepted: true, post:
     false}`, so the device posts no comment; every other comment of the task is refused with `params_invalid` and its
     reason; none of them asks or takes a dedupe slot (H5/H6). While `pull_records` and `pull_records_release` are
     on, a `github.comment` of any other task that names one is refused with its reason, or accepted with `{refused:
     not_core|not_kept}` and posted as before.
     A visual review record (`visual_record` of a `review.verdict`, the kind `visual_review`) is decided as a review
     record without `review_recorded` while `pull_records` and `pull_records_visual_review` are on, and with
     `records_decide` on as well answers `review_record: {accepted: true, decides: true}`; a `github.comment` that
     names a visual review comment (`visual_comment`) is `rejected` with `visual_recorded` while the visual record
     decides, for a listed coordinated core repository; both are answered and kept under `review_record`. So is a
     `github.comment` that names `plain_comment`: `rejected` with `note_instead` on a pull request of such a
     repository, where the operation `pull.note` takes its place (ADR-2925).
     H3f, H3g and H3h are one path (`_record_decision`, `agent_hub.operations.review_records`): a registration
     names at most one record, its kind's decision is made once and refused after the dedupe slot, and its outcome is
     kept in the audit detail under the record's field, which a repetition answers;
   - H4 the type's limits (`agent_hub.operations.limits`) - else `denied` (`limit_exceeded`/`budget_exceeded`); only a
     main session may turn to a person or book its task as done: `human.question` / `human.approval` /
     `person.request` / `task.complete` of a subagent (depth > 0) is `denied` (`rights_denied`, ADR-076 section 3,
     HOT-53);
   - H4a no session hands anything to a person (ADR-2911 as amended by #3282): `human.question`, `human.approval` and
     `person.request` of a main session are `rejected` (`question_needs_reason`, a code every published runner knows),
     with or without a reason and whatever the switch `work_through`; the session does the work;
   - H5/H6 with a dedupe slot: a held slot makes the operation a `duplicate` of its holder, otherwise the operation
     takes the slot for the type's window (`agent_hub.operations.dedupe`); without a slot it is accepted directly.
   - Routing (rule E-62, ADR-538 section 4b point 1, `limits.api` 6; `agent_hub.central.store.route_operation`): an
     accepted operation goes to a central executor only when its registration names `handover: true` (with the
     session's `boot_key` and the device's `boot_sig` over it, which the hub stores with the operation and never
     checks: the executor verifies it), the registering runner announced `central.handover`, and the operation's newest
     route of the pre-check (`agent_hub.central.transfers`) names that device and an executor that still serves the
     session under the same certification - that executor. Such a registration the hub cannot route is `rejected` with
     `params_lost` (nothing ran; a new attempt starts with a new route). The answer names the executor (`executor_id`,
     also on a repetition): that device executes the operation and reports it, the session's device does not; it gets
     the hint `reconcile`. Registration, rights and dedupe do not change; a registration without `handover` is executed
     by the session's device as before.
5. The decision is written: the operation row (`state`, `error_code`, `duplicate_of`, `decided_at`, `executor_id`;
   `boot_key` and `boot_sig` of a hand-over come with the row of step 3),
   transition 2 (`at` = hub time, `by_id` NULL = the hub) and the audit row `operation.<state>` (actor: the
   requesting session as `main_agent`/`subagent` on behalf of the registration's `triggered_by` when it names an
   active member of the org, else of nobody; `device_id` the device, ADR-095 section 4; detail with the local check,
   `github_identity` and `triggered_by`). A repetition of a `person.request` accepted before H4a refused it answers the
   task it captured (`request_task_id`). An accepted `task.capture` answers the open
   target of its ignored entry (`capture`), else assigns the one it names or a task it captures
   (`agent_hub.tasks.repairs`, ADR-2778). An accepted `pull.note` stores its note and tells the task responsible for
   the pull request, a `pull.note_list` answers a page of the notes (`note`, `agent_hub.records.notes`, ADR-2925). An
   accepted `ci.rerun` stores the start of the named checks (`ci_start`, `agent_hub.cistart.operations`, ADR-889), an
   accepted `github.release_rules` the release of a rules pull request (`agent_hub.personacts.rulesops`, ADR-4767). A
   `subagent.request` of a task pinned to a
   combination (ADR-1027) whose `child_model` lies outside it is `rejected` `params_invalid` by H4b
   (`_combination_refusal`): the child runs the task's program, family and access kind; one of a task pinned to a
   further program is `rejected` `combination_unavailable` (detail `subagents`, ADR-1027 section 13: these programs run
   no subagent yet), before any child or device. One of a task without a pin whose model no access kind of the hub's
   catalog offers is `rejected` `model_not_allowed`, whatever the child's profile, unless it is the reviewer of
   ADR-1882 decision 4: the hub alone judges a subagent's model, the runner checks only its syntax (rule E-76,
   ADR-1882 amendments of 2026-12-21 and 2026-12-22). The answer of these two refusals names the reason and the models
   that are allowed (`child_refused`, `agent_hub.operations.child_refusal`) to a device that announced
   `child.refusal`. A `subagent.request` with the profile `review` and no model is a Review 1 and runs the
   implementer's agent program (`_review_1`, ADR-4487). H4c (ADR-1259 section 3, rule
   E-76, `agent_hub.operations.dispatch`): a `github.workflow_dispatch` without `dispatch_pull` (or without a known fact
   `workflow`) is `rejected` `params_invalid`, one whose workflow file is no state the default branch held (`changed`)
   or one the branch added (`new`) (ADR-1259 amendment of 2026-12-21),
   or none of whose tags is a link of the task (`hub.pr_link`) under its epoch, is `rejected` `rights_denied` with its
   reason (`dispatch_pull: {refused}`); an accepted one answers the tag the hub matched (`dispatch_pull`), also on a
   repetition. The decision is one lookup per registration, reused for refusal and answer (ADR-1191).
   H4d (ADR-3800, rule E-76, `agent_hub.operations.rerun`): a `github.rerun` whose facts (`rerun_target`) name a run
   of a workflow that ran heavy work in the CI, or one that is not of a pull request of the task and is a fork's, a
   release's, of a repository the hub coordinates, or not known to the hub as a branch's, is `rejected`
   `rights_denied` with its reason (`rerun_target: {refused}`), else it passes. An accepted
   `subagent.request` creates the child
   session (`agent_hub.operations.children`; its `github_identity` is the registration's, else the parent session's,
   its `triggered_by` the registration's while it names an active member of the org, else nobody -
   `steps.on_behalf_of`, ADR-083 section 2, ADR-636 -, its `agent_profile` the snapshot of `child_profile`, ADR-094
   section 1, named `analysis` on an analysis task, ADR-097 section 2, its `requested_model` the registration's
   `child_model`, else for a subagent of an orchestrator task at any depth the organization's executor model - a
   subagent below one whose request named its own model follows that one, unless a person chose the task's model,
   which it then runs on -, ADR-1012 section 4)
   and answers its ID, and when the registration named a `child_profile`, or the requesting session is an
   orchestrator session (so its runner never starts the child with the parent's computed profile), the child's
   effective profile (`child_profile`, null for every right, in the device's form, `profiles.device_state.device_json`);
   `child_elsewhere: true` when the hub placed
   the child on another device than the requesting one (ADR-631 section 7).
   The child's device is decided before the decision is written (`children.child_device`): when the task's model is
   chosen and the requesting device has not announced `task.model`, a subagent of such a parent is refused until the
   device is updated or the model cleared - the request is `denied` with `model_not_allowed` (`CHILD_MODEL_REFUSAL`),
   no child is created and none is placed on another device (ADR-641 section 2 as amended). The
   hub decides the model access of the child in the same transaction, on whichever device it places it
   (`children.create_child`) - of one that waits without a device once it is placed
   (`agent_hub.sessions.child_retry.place`) -, for the model the registration names
   (`child_model`, ADR-818 section 5), and answers the order as `child_access` - only to a device whose runner
   announced `model.access_order`, because the parser of an older runner refuses unknown fields of this answer (null
   while the hub made no decision) -, and with it `child_model` `{model_id, required}`: the model the hub decided that
   access for - the registration's, else the model of the task owner's setting for subagents (ADR-1032, then with
   `source` `subagent_setting`), else the task's, all three required, else the owner's default -, so the child's
   runner starts it on that model and as a required one where the hub says so, also when the request named none
   (ADR-641 section 2). A `subagent.request` naming a `github_identity` passes the feature gate of the org first
   (`409 peer_outdated`, nothing stored). One whose child would take the subagent setting follows the rule of the
   task's model above: while the requesting device has not announced `model.access_order` it is `denied` with
   `model_not_allowed`, no child is created, and a child placed elsewhere goes only to a device that announced it
   (`agent_hub.operations.children.child_device`, ADR-1032 section 6).
   The answer of an accepted `subagent.request` names the size of a new VM of the child as `child_vm_cpus` - the
   `session_vm_cpus` of its workgroup, which every entry of the device state names as `vm_cpus` (ADR-1085) - only to a
   device whose runner announced `vm.cpus` (the parser of an older runner refuses unknown fields of this answer): the
   child starts before the next device state lists it, and the runner never guesses a size for it. In the same way it
   names the agent program of a child of another program than the first one that this device starts as `child_program`
   (ADR-1027) - only to a device whose runner announced `child.program`; no other device keeps such a child
   (`agent_hub.operations.placement.parent_starts`).

5a. While the switch `placed_test_runs` is on, a `test.run`'s VM is placed by the hub itself (ADR-1776: the work start
   of kind `run`, the session's own device by the same path; off, the runner runs it as before); the hub takes no
   copy of a workspace (ADR-631, addendum of 2026-12-12), and a registration that names `workspace_copy` (a runner
   before it) is refused `400 request_invalid` like any unknown field.

5c. A `mac.request` or `mac.release` while the switch `mac_booking` is on and the device announced `mac.booking`
   (ADR-1106, `agent_hub.macbooking.registration`): an accepted `mac.request` of a workgroup whose booked box is in
   another device's stock, or whose booking still waits for the `mac.request` that created it, is `rejected`
   (`workvm_unavailable`, asked again) before the decision is written, and the answer names which refusal it is
   (`mac_booking_refused`, `pending` or `elsewhere`) to a device that announced `mac.refusal`; otherwise the accepted
   operation books the workgroup's Mac, takes it for the session or releases the session's hold, and the answer names
   the order (`mac_booking`), also on a repetition.

5d. An accepted `github.create_pull_request` or `github.update_pull_request` whose registration names its repository
   (`pull_page`, PR-2279) answers the address of the pull request's page without its number while the switch
   `pull_page_link` is on and the repository is a listed, coordinated repository of the task's organization
   (`agent_hub.operations.pullpage`), also on a repetition; the device puts that line first in the text it writes.

5e. An accepted `github.checkout`, `github.bundle` or `github.merge_base` of a platform device whose registration names
   its repository (`git_mirror`, ADR-4717) answers a ticket of the Git mirror for a covered repository. The route adds
   it after the commit, also on a repetition (`agent_hub.gitmirror.grant`): no statement, no lock held for it.

6. The task's state follows its running operations (`agent_hub.sessions.taskstate.settle`, ADR-4581) and its attention
   record is refreshed (`agent_hub.attention.store`, ADR-076; the last lock of the transaction).

After the commit the caller sends the recorded effects: the `operation` frame for the org's browsers (and, with a
child, its `session`/`task` frames and the `session.start` hint).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Container, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, NamedTuple, cast
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub import compat
from agent_hub.agents import choice, combinations, implementer, pinning, programs, review2_fallback, review_child
from agent_hub.audit.agents import agent_kind
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.auth.fields import B64u32, B64u64, ModelId, Strict, Uuid7
from agent_hub.capacity import marks
from agent_hub.central import store as central
from agent_hub.cistart import operations as ci_operations
from agent_hub.config import DEFAULT_DEVICE_ONLINE_SECONDS, DEFAULT_SUBAGENT_LIMITS, ModelCatalog, SubagentLimits
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.db import kept as kept_reads
from agent_hub.device import decisions
from agent_hub.device import row as device_row
from agent_hub.device.features import (
    CHILD_PROGRAM,
    CHILD_REFUSAL,
    MAC_REFUSAL,
    MODEL_ACCESS_ORDER,
    ORCHESTRATOR_LOOKUPS,
    PROFILE_TOOLS,
    REVIEW_ENDED,
    REVIEW_ONCE,
    VM_CPUS,
    announced,
    features_and_version,
    features_of,
)
from agent_hub.errors import HubError
from agent_hub.events.store import append_events, check_events, recheck_events, send_events
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, FINDING_CLASSES, OFF, RECORDS_DECIDE, TASK_TODOS, Switches
from agent_hub.github import identities
from agent_hub.gitmirror import grant as git_mirror_grant
from agent_hub.handling import settings as handling_settings
from agent_hub.macbooking import registration as mac_registration
from agent_hub.macbooking import store as mac_store
from agent_hub.merging import requests as merge_requests
from agent_hub.milestones import operations as milestone_ops
from agent_hub.models import access
from agent_hub.notifications.rules import Notification
from agent_hub.operations import (
    child_refusal,
    children,
    dedupe,
    dispatch,
    labels,
    limits,
    local_ci_records,
    notice_records,
    placement,
    pullpage,
    readying,
    rehearsal,
    release_records,
    releases,
    remote,
    rerun,
    review_records,
    reviews,
)
from agent_hub.operations.children import Parent
from agent_hub.operations.steps import OperationRef, add_transition, audit_step, carries, on_behalf_of
from agent_hub.operations.types import (
    FEATURE_TYPES,
    HUMAN_TYPES,
    MAIN_ONLY,
    OPERATION_TYPES,
    PERSON_REQUEST,
    QUESTION_REFUSED,
    SUBAGENT_REQUEST,
    TASK_CAPTURE,
    window,
)
from agent_hub.orgs import rights
from agent_hub.outbox.base import moment
from agent_hub.outbox.bodies import OperationErrorCode, Time
from agent_hub.outbox.handlers_operation import operation_row
from agent_hub.personacts import rulesops
from agent_hub.profiles import model as profile_model
from agent_hub.profiles import store as profiles
from agent_hub.profiles.device_state import device_json
from agent_hub.records import contained, notes, outside, outside_hold, review
from agent_hub.records import operations as todo_ops
from agent_hub.scheduler import settings
from agent_hub.sessions import compaction
from agent_hub.sessions.derive import CLOSED, FINAL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task, lock_tasks, settle
from agent_hub.tasks import repairs, requests

LOG = logging.getLogger("agent_hub.operations.register")
Connection = psycopg.Connection[Any]
OperationType = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$", max_length=64)]
Epoch = Annotated[int, Field(ge=1, le=2**31 - 1)]
DECISION_SEQ = 2
PARAMS_KIND = "operation.params"
GITHUB_PREFIX = "github."
IDENTITY_FREE = frozenset({"github.request_connection", "github.list_identities", rulesops.TYPE})
"""The `github.*` types that act with no identity (no backstop for them, H2a)."""
REPLAY_FIELDS = 12
"""The columns of `REPLAY_AUDIT`."""
REPLAY_AUDIT = (
    "SELECT detail->>'local_check', detail->>'review_record', detail->>'task_todo', detail->>'task_todo_refused',"
    " detail->>'local_ci_record', detail->>'notice_record', detail->>'release_record', detail->>'review_ended',"
    " detail->>'review_record_head', detail->>'review_record_task', detail->>'review_record_admin',"
    " detail->>'review_record_moved'"
    " FROM hub.audit WHERE org_id = %s AND target_id = %s AND seq > 0 AND task_id = %s AND target_kind = 'operation'"
    " AND action IN ('operation.accepted', 'operation.rejected', 'operation.denied', 'operation.duplicate')"
    " ORDER BY (- seq) DESC LIMIT 1"
)
"""The audit row of an operation's decision (none for most accepted ones, `_audited`), which keeps the `local_check` of
its registration, the record it decided under
the record's field (`review_record`, then from the fifth column on every other field of `review_records.ANSWERS` in its
order; a row keeps at most one of them), of a to-do operation the digest of its clear field and whether its work was
refused (`_replay`, #2328), whether check H3b ended its review comment (`review_ended`,
contracts/changes/PULL-RECORDS-REVIEW-ENDED.md), and in its last four columns what a review record's row keeps beside
its outcome (`review_records.NOTES`, contracts/changes/REVIEW-RECORD-NOT-STRICTER.md).

The organization, the operation and `seq > 0` (true of every row) are the key and the predicate of the index
`audit_org_target_newest` (`org_id`, `target_id`, `(- seq)`, migration `20261218203702_audit_target_action`), and
`ORDER BY (- seq) DESC` is the order `seq` ascending of that index read backwards: the plan reads the few rows of one
operation, never the audit history of its task, which `audit_task` would walk in the order `seq` (ADR-1191). The
organization is the operation's own, the one `audit_step` wrote with its rows, so the result is the row the lookup by
task, kind and operation read before."""
FUTURE_SKEW = timedelta(seconds=120)
"""How far `requested_at` may lie ahead of the hub clock (the signature window of 03-api.md section 1)."""
CHILD_MODEL_REFUSAL = "model_not_allowed"
"""The error code of a `subagent.request` denied because the task's model is chosen and the parent's device has not
announced `task.model` (module docstring, step 5; ADR-641 section 2 as amended): an existing code of the closed list,
so the runner of the parent's outdated device reads the answer - its copy of the list refuses a code it does not know,
and its decision parser takes a denied answer only with `state`, `replayed` and `error_code`."""
CHILD_VERSION_REFUSAL = "workvm_unavailable"
"""The error code of a `subagent.request` denied because the parent's device runs a runner below the minimum runner
version and no other device takes the child (KONZEPT E-89, `agent_hub.operations.placement.below_minimum`): an
existing code of the closed list that an older runner reads, and that says what is true for the session - no place
for the request now, ask again later. It wins over `CHILD_MODEL_REFUSAL`: updating the runner settles both."""
CHILD_CAPACITY_REFUSAL = "workvm_unavailable"
"""The error code of a `subagent.request` denied because no usable eligible device has room for the child now and the
child cannot wait for a device: the parent's runner has not announced `capacity.move` or no other active device of the
workgroup did (rule E-92, `agent_hub.operations.placement.Waits`, only while the hub switch `child_anywhere` is on; a
reviewer of its own program, ADR-1882, that no device could ever start falls back in `_review_fallback` instead): the
same existing code of the closed
list as `CHILD_VERSION_REFUSAL`, read by every runner, and what is true - no place for a work VM of the child now, ask
again later. No full or ineligible device is named instead."""
TASK_LIVE_REFUSAL = "limit_exceeded"
"""The error code of a `subagent.request` denied because no usable eligible device has room for the child now and its
task holds as many sessions that have not ended as the hub setting `AGENT_HUB_SUBAGENT_MAX_TASK_LIVE` allows
(`agent_hub.operations.placement.Waits.full`, only while the hub switch `child_anywhere` is on): the code of every
subagent limit of the hub (ADR-088 section 2, check H4, `agent_hub.operations.limits.subagent_limit`), which every
runner answers with the sentence that names the subagent limits and their settings
(`agent_runner.subagents.limits.denied_message`) and the task's attention shows as `limit_reached`."""
DEVICE_WAITING_REFUSAL = "limit_exceeded"
"""The error code of a `subagent.request` denied because no usable eligible device has room for the child now and as
many first children of the sessions of its parent's device wait without a device as the hub setting
`AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING` allows (`agent_hub.operations.placement.Waits.full` naming that setting, only
while the hub switch `child_anywhere` is on): the code of every subagent limit, as `TASK_LIVE_REFUSAL`."""


class DedupeRequest(Strict):
    """The dedupe slot of the request (04-crypto.md section 4.10)."""

    epoch: Epoch
    tag: B64u32


MIRROR_TYPES = frozenset(
    {
        "github.get_pull_request",
        "github.list_reviews",
        "github.get_checks",
        "github.get_job_logs",
        "github.list_pull_requests",
    }
)
"""The types the routes of the GitHub mirror answer (`agent_hub.ghmirror.sessionread`, `sessionchecks`,
`sessionlist`)."""


class RegistrationRequest(Strict):
    """Body of `POST /v1/device/operations` (`contracts/api/device-operations.request.json`)."""

    operation_id: Uuid7
    session_id: Uuid7
    task_id: Uuid7
    wg_id: Uuid7
    type: OperationType
    requested_at: Time
    local_check: Literal["passed", "rejected"]
    error_code: OperationErrorCode | None = None
    dedupe: DedupeRequest | None
    params_event: dict[str, Any]
    github_identity: Uuid7 | None = None
    triggered_by: Uuid7 | None = None
    child_profile: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")] | None = None
    child_model: ModelId | None = None
    """For `subagent.request`: the model the request asked for (ADR-818 section 5); the hub decides the child's access
    for it as a required model."""
    child_compaction: Literal["task", "on", "off"] | None = None
    """For `subagent.request`: the earlier compaction its order named, or `task` for none (ADR-5798); a runner that
    names it reads `child_compact_tokens` of the answer."""
    person_request: requests.PersonRequest | None = None
    task_capture: repairs.TaskCapture | None = None
    """For a `task.capture` that passed the local checks: the ignored entry and who repairs it - a new task with its
    sealed title and text, or an existing task or pull request (ADR-2778, `agent_hub.tasks.repairs`)."""
    milestone_query: milestone_ops.MilestoneQuery | None = None
    """For `milestone.list` and `milestone.show` (ADR-1049 section 8): the clear fields the hub answers from."""
    milestone_link: milestone_ops.MilestoneLink | None = None
    """For `milestone.link_pr` and `milestone.link_task` (ADR-1049 section 8): the milestone and the task's link row."""
    task_todo: todo_ops.TaskTodo | None = None
    """For `task.todo_*` and, from a runner of hub API 10, `task.complete` (pull-request-records.md, switch
    `task_todos`): the clear fields the hub answers from (`agent_hub.records.operations`)."""
    label_ci: labels.LabelFacts | None = None
    """For a type that sets labels and passed the local checks: the facts of the label `ci` (ADR-983, H3a)."""
    review_once: reviews.ReviewFacts | None = None
    """For a type that can write a review comment and passed the local checks: the facts of the review comments of
    the pull request's head (ADR-1145, H3b)."""
    merge_release: releases.ReleaseFacts | None = None
    """For a `github.merge` that passed the local checks: whether its base or head is a release branch (H3c)."""
    merge_target: releases.MergeTarget | None = None
    """For a `github.merge` that passed the local checks: the pull request and head the hub's merge request pins (H3d,
    ADR-1905)."""
    mac_booking: mac_registration.MacFacts | None = None
    """For a `mac.request` that passed the local checks: its duration in plaintext (ADR-1106, step 5c)."""
    dispatch_pull: dispatch.DispatchFacts | None = None
    """For a `github.workflow_dispatch` that passed the local checks: the link tags of the open pull requests of its
    branch (ADR-1259 section 3, H4c)."""
    ready_target: readying.ReadyFacts | None = None
    """For a `github.update_pull_request` that passed the local checks, only from a runner of WP-29b: whether it takes
    a draft out of draft and, if so, the pull request and head in plaintext (`agent_hub.operations.readying`, H3e)."""
    review_record: review_records.RecordFacts | None = None
    """For a `review.verdict` that passed the local checks, only from a runner toward a hub of `limits.api` 12: the
    clear facts of the review the session recorded (`agent_hub.operations.review_records`, H3f)."""
    local_ci_record: local_ci_records.CiFacts | local_ci_records.Unreadable | None = None
    """For a `github.comment` of a local CI report that passed the local checks, only from a runner toward a hub of
    `limits.api` 13: the clear facts of the run the report states, or that it is unreadable
    (`agent_hub.operations.local_ci_records`, H3g)."""
    notice_record: notice_records.NoticeFacts | None = None
    """For a `github.update_issue` or `github.update_pull_request` with `notice` that passed the local checks, only from
    a runner toward a hub of `limits.api` 13: the clear facts of the session's notice (`notice_records`, H3h)."""
    release_record: release_records.ReleaseFacts | None = None
    """For a `github.comment` that passed the local checks, only toward a hub that publishes `limits.release_record`
    true: the clear facts of the release record the session gave (`agent_hub.operations.release_records`, H3f
    (release))."""
    visual_record: review_records.VisualFacts | None = None
    """For a `review.verdict` that passed the local checks, only from a runner toward a hub of `limits.api` 13: the
    clear facts of the visual review the session recorded (H3f, "The visual review as a record")."""
    visual_comment: review_records.VisualComment | None = None
    """For a `github.comment` of a visual review comment that passed the local checks, only from a runner toward a hub
    of `limits.api` 13: its pull request (H3f), refused while the visual review record decides."""
    plain_comment: review_records.PlainComment | None = None
    """For a `github.comment` that passed the local checks and whose text is no record, review or command, only from a
    runner toward a hub of `limits.api` 15: its issue or pull request, refused where a note takes its place (H3f,
    ADR-2925)."""
    pull_note: notes.PullNote | None = None
    """For a `pull.note` or `pull.note_list` that passed the local checks: the pull request, and for a note its class
    and head (ADR-2925, `agent_hub.records.notes`)."""
    ci_rerun: ci_operations.CiRerun | None = None
    """For a `ci.rerun` that passed the local checks: the pull request, its head and the checks that run again (ADR-889,
    `agent_hub.cistart.operations`)."""
    rules_release: rulesops.RulesRelease | None = None
    """For a `github.release_rules` that passed the local checks: the pull request and the head the person released
    (ADR-4767, `agent_hub.personacts.rulesops`)."""
    pull_page: pullpage.PullPageFacts | None = None
    """For a `github.create_pull_request` or a `github.update_pull_request` that changes the text and passed the local
    checks, only from a runner of PR-2279: the repository in plaintext, whose page address the hub answers while its
    switch `pull_page_link` is on (`agent_hub.operations.pullpage`)."""
    mirror_target: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    """For a GitHub operation the hub's mirror may answer (`MIRROR_TYPES`) and that passed the local checks, only from a
    runner toward a hub of `limits.api` 17: the digest of what it reads (`agent_hub.ghmirror.sessionread.target`), kept
    with the operation; the mirror's routes answer the operation for that alone."""
    rerun_target: rerun.RerunFacts | None = None
    """For a `github.rerun` that passed the local checks, only from a runner toward a hub of `limits.api` 20: the facts
    of the run it re-runs (ADR-3800, check H4d, `agent_hub.operations.rerun`)."""
    review_pull: implementer.ReviewPull | None = None
    """For a `subagent.request` that passed the local checks, only from a runner toward a hub of `limits.api` 23: the
    pull request a Review 1 is for, by its tags (ADR-4487, check H4b, `agent_hub.agents.implementer`)."""
    git_mirror: git_mirror_grant.GitMirrorFacts | None = None
    """For a `github.checkout`, `github.bundle` or `github.merge_base` that passed the local checks, only from a runner
    toward a hub of `limits.api` 24 that publishes `limits.git_mirror` true: the repository in plaintext, for which the
    hub answers a ticket of the Git mirror (ADR-4717, `agent_hub.gitmirror.grant`)."""
    handover: Literal[True] | None = None
    """For an operation that passed the local checks and whose pre-check the central executor of its route answered,
    only to a hub with `limits.api` 6: the operation is handed over to that executor (ADR-538 section 4b point 1,
    routing of step 4), with `boot_key` and `boot_sig`."""
    boot_key: B64u32 | None = None
    """With `handover`: the session's boot key, which the executor seals the result to (04-crypto.md section 4.15f)."""
    boot_sig: B64u64 | None = None
    """With `handover`: the device's signature over the boot key (label `handover-boot`), which the executor verifies;
    the hub only stores it and hands it on."""

    def check_form(self) -> None:
        """The error code comes exactly with `local_check: "rejected"` (the contract's `oneOf`); `label_ci` and
        `review_once` only with `local_check: "passed"` (the contract's `oneOf`); `mac_booking` only with a
        `mac.request` that passed; `dispatch_pull` only with a `github.workflow_dispatch` that passed; `task_capture`
        only with a `task.capture` that passed; `pull_note` only with a `pull.*` type that passed; `ci_rerun` only
        with a `ci.rerun` that passed; `rules_release` only with a `github.release_rules` that passed; `handover`,
        `boot_key` and `boot_sig` together, and only with `local_check: "passed"`."""
        if (self.local_check == "rejected") != (self.error_code is not None):
            raise HubError("request_invalid", detail={"pointers": ["/error_code"]})
        if self.label_ci is not None and self.local_check != "passed":
            raise HubError("request_invalid", detail={"pointers": ["/label_ci"]})
        if self.review_once is not None and self.local_check != "passed":
            raise HubError("request_invalid", detail={"pointers": ["/review_once"]})
        if self.dispatch_pull is not None and (self.local_check != "passed" or self.type != dispatch.TYPE):
            raise HubError("request_invalid", detail={"pointers": ["/dispatch_pull"]})
        if self.mac_booking is not None and (self.local_check != "passed" or self.type != mac_registration.REQUEST):
            raise HubError("request_invalid", detail={"pointers": ["/mac_booking"]})
        if self.ready_target is not None and (
            self.local_check != "passed" or self.type != readying.TYPE or not self.ready_target.complete()
        ):
            raise HubError("request_invalid", detail={"pointers": ["/ready_target"]})
        # the fields that name a record (H3f, H3g, H3h): each only for its types, after passed local checks, at most one
        misplaced = review_records.misplaced(self.type, self.local_check, self.records())
        if misplaced is not None:
            raise HubError("request_invalid", detail={"pointers": [misplaced]})
        for name, given, types in (
            ("merge_release", self.merge_release, frozenset({releases.MERGE_TYPE})),
            ("merge_target", self.merge_target, frozenset({releases.MERGE_TYPE})),
            ("mirror_target", self.mirror_target, MIRROR_TYPES),
            ("rerun_target", self.rerun_target, frozenset({rerun.TYPE})),
            ("review_pull", self.review_pull, frozenset({SUBAGENT_REQUEST})),
            ("task_capture", self.task_capture, frozenset({TASK_CAPTURE})),
            ("pull_note", self.pull_note, notes.TYPES),
            ("ci_rerun", self.ci_rerun, frozenset({ci_operations.TYPE})),
            (rulesops.FIELD, self.rules_release, frozenset({rulesops.TYPE})),
            ("pull_page", self.pull_page, pullpage.TYPES),
            (git_mirror_grant.FIELD, self.git_mirror, git_mirror_grant.TYPES),
        ):
            if given is not None and (self.local_check != "passed" or self.type not in types):
                raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
        handed = (self.handover, self.boot_key, self.boot_sig)
        if any(part is not None for part in handed) and (None in handed or self.local_check != "passed"):
            raise HubError("request_invalid", detail={"pointers": ["/handover"]})

    def records(self) -> dict[str, object | None]:
        """The fields of the registration that name a record, by field (`review_records.RECORD_TYPES`)."""
        return {
            review_records.FIELD: self.review_record,
            review_records.LOCAL_CI_FIELD: self.local_ci_record,
            review_records.NOTICE_FIELD: self.notice_record,
            review_records.RELEASE_FIELD: self.release_record,
            review_records.VISUAL_FIELD: self.visual_record,
            review_records.VISUAL_COMMENT_FIELD: self.visual_comment,
            review_records.PLAIN_COMMENT_FIELD: self.plain_comment,
        }

    def handed_over(self) -> central.Handover | None:
        """The hand-over the registration names, None without one (`check_form` passed)."""
        if self.handover is None:
            return None
        return central.Handover(operation=UUID(self.operation_id), session=UUID(self.session_id))

    def boot(self) -> tuple[bytes | None, bytes | None]:
        """`boot_key` and `boot_sig` as the operation row stores them, both None without a hand-over."""
        if self.boot_key is None or self.boot_sig is None:
            return None, None
        return b64u_decode(self.boot_key, 32), b64u_decode(self.boot_sig, 64)


@dataclass
class Outcome:
    """The answer of a registration and what to announce after the commit."""

    body: dict[str, Any]
    effects: Effects = field(default_factory=Effects)
    notices: list[Notification] = field(default_factory=list)
    """Notification rows the registration wrote (a milestone's transition, ADR-1049), published after the commit."""
    ended_merges: list[UUID] = field(default_factory=list)
    """The hub's merge requests that gave way to a `github.merge` (`merge_requests.for_task`), noted for the
    coordinator after the commit (`merge_requests.note_ended`)."""


CAPTURE = "capture"
"""The field of the hub's answer to an accepted `task.capture` (`agent_hub.tasks.repairs`)."""
NOTE = "note"
"""The field of the hub's answer to an accepted `pull.note` or `pull.note_list` (`agent_hub.records.notes`)."""


@dataclass(frozen=True)
class _Session:
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    device_id: UUID | None
    vm_id: str | None
    depth: int


def _invalid(*pointers: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": list(pointers)})


def _session(connection: Connection, session_id: UUID, device: UUID) -> _Session:
    row = connection.execute(
        "SELECT org_id, wg_id, task_id, device_id, vm_id, depth FROM hub.session WHERE id = %s", (session_id,)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    found = _Session(*row)
    if found.device_id != device:
        raise HubError("forbidden")
    return found


def _check_header(request: RegistrationRequest, header: dict[str, Any]) -> None:
    expected = {
        "kind": PARAMS_KIND,
        "ref": request.operation_id,
        "scope_id": request.wg_id,
        "task": request.task_id,
        "session": request.session_id,
    }
    wrong = [f"/params_event/header/{name}" for name, value in expected.items() if header[name] != value]
    if request.dedupe is not None and header["epoch"] != request.dedupe.epoch:
        wrong.append("/dedupe/epoch")
    if wrong:
        raise _invalid(*wrong)


def _check_session(request: RegistrationRequest, session: _Session) -> None:
    wrong = [
        pointer
        for pointer, given, actual in (
            ("/task_id", request.task_id, session.task_id),
            ("/wg_id", request.wg_id, session.wg_id),
        )
        if given != str(actual)
    ]
    if wrong:
        raise _invalid(*wrong)


def _answer(
    connection: Connection,
    state: str,
    error_code: str | None,
    duplicate_of: UUID | None,
    child: UUID | None,
    *,
    with_profile: bool = False,
    with_access: bool = False,
    lookups: bool = False,
    tools: bool = False,
    with_cpus: bool = False,
    with_program: bool = False,
    knows_outdated: bool = False,
    request: RegistrationRequest | None = None,
) -> dict[str, Any]:
    """The response body of a decision; `child_profile` (the child's effective profile) only for a registration that
    named one (an older runner never does and would not know the field), as the device gets it
    (`profiles.device_state.device_json`: `lookups`, whether it announced `orchestrator.lookups`, ADR-912 §4, and
    `tools`, whether it announced `profile.tools`, rule E-76 - a runner stores this answer and starts the child with it
    before the next desired state), `child_access` (the child's access order, null without a decision, as for a child
    that waits for a device; a child on another device starts from its own device's state, never from this answer) and
    `child_model` (the model that order was decided for and whether it is required, `access.model_of`) only with
    `with_access`: for a device whose runner obeys the orders; `child_vm_cpus` (the size of a new VM of the child, its
    workgroup's `session_vm_cpus`, ADR-1085) only with `with_cpus`: for a device whose runner announced `vm.cpus`;
    `child_program` (the agent program of a child of another program than the first one that this device starts,
    `_child_program`, ADR-1027), with whose model `child_model` then agrees, only with
    `with_program`: for a device whose runner announced `child.program`; `child_compact_tokens` (the number the
    child's program is given to compact early, `_child_compaction`, ADR-5798) only for a registration that
    named `child_compaction`, as an older runner never does and would refuse the field; the error code in the form the
    device reads (`compat.device_code`: `runner_outdated` only with `knows_outdated`, for a device whose runner
    announced `code.runner_outdated`, else the code that device read for the refusal of `request` before)."""
    body: dict[str, Any] = {"state": state}
    if state in ("denied", "rejected"):
        op_type = None if request is None else request.type
        body["error_code"] = compat.device_code(error_code, knows=knows_outdated, op_type=op_type)
    elif state == "duplicate":
        original = cast(
            tuple[str, UUID | None],
            connection.execute(
                "SELECT state, result_event_id FROM hub.operation WHERE id = %s", (duplicate_of,)
            ).fetchone(),
        )
        body["duplicate_of"] = str(duplicate_of)
        body["original"] = {"state": original[0]}
        if original[1] is not None:
            body["original"]["result_event_id"] = str(original[1])
    elif child is not None:
        body["child_session_id"] = str(child)
        if remote.elsewhere(connection, child):
            body["child_elsewhere"] = True
        if with_profile:
            found = profiles.effective(connection, child)
            body["child_profile"] = None if found is None else device_json(found, lookups=lookups, tools=tools)
        if with_access:
            body["child_access"] = access.orders(connection, [child]).get(str(child))
            # the model that order was decided for: the child starts on it, required where the hub says so
            body["child_model"] = access.model_of(connection, child)
        if with_cpus:
            body["child_vm_cpus"] = _child_vm_cpus(connection, child)
        if with_program and "child_elsewhere" not in body:
            body.update(_child_program(connection, child, with_model=with_access))
        if request is not None and request.child_compaction is not None and "child_elsewhere" not in body:
            body.update(_child_compaction(connection, child, body.get("child_model")))
    return body


CHILD_PROGRAM_SQL = (
    "SELECT COALESCE(sc.agent_program, c.agent_program), COALESCE(sc.provider_family, c.provider_family),"
    f" {access.PROGRAM_MODELS}, COALESCE(sc.access_kind, c.access_kind)"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id WHERE s.id = %s"
)
"""The program, family and named models of a child as its entry of the device state reads them (`agent_hub.sessions.
device_state.SESSIONS_SQL`): its own combination, else its task's, and the models the access decision reads as well
(`access.PROGRAM_MODELS`); four probes of primary keys."""


def _child_program(connection: Connection, child: UUID, *, with_model: bool) -> dict[str, Any]:
    """`child_program` of a child this device starts (ADR-1027, contracts/changes/ADR-1027-child-program.md): what the
    child's entry of the next device state names as `agent_program` and `program`; with `with_model` the `child_model`
    of that program, which the family's list decides and no default model of the first program
    (`programs.session_model`). Empty for a child of the first program, which the runner starts without a name."""
    program, family, models, kind = _one(connection, CHILD_PROGRAM_SQL, (child,))
    if programs.PROGRAM_TOOLS.get(program) is None:
        return {}
    decision = programs.state_entry(program, family, *models, kind=kind)
    found: dict[str, Any] = {"child_program": {"agent_program": program, "program": decision}}
    if with_model:
        named = decision["model_id"]
        found["child_model"] = {"model_id": named, "required": named is not None}
    return found


CHILD_COMPACTION_SQL = CHILD_PROGRAM_SQL.replace("SELECT ", f"SELECT {compaction.FACTS}, ", 1)
"""What the one rule of the earlier compaction reads of a child (`compaction.decide`), then the columns of
`CHILD_PROGRAM_SQL`; probes of primary keys."""


def _child_compaction(connection: Connection, child: UUID, model: dict[str, Any] | None) -> dict[str, int]:
    """`child_compact_tokens` of a child this device starts: what its entry of the next device state names as
    `compact_tokens`, by the same rule and for the same model; empty for a child that does not compact early. `model`:
    the `child_model` of the answer, None when it names none."""
    facts, program, family, models, kind = _one(connection, CHILD_COMPACTION_SQL, (child,))
    if programs.PROGRAM_TOOLS.get(program) is not None:
        named = programs.session_model(family, *models, kind=kind)
    else:
        named = (access.model_of(connection, child) if model is None else model)["model_id"]
    known = settings.access()
    window = compaction.window_of(None if known is None else known.catalog, named)
    found = compaction.of_row(facts, window, program)
    return {} if found.setting is None else {compaction.ANSWER: found.setting}


def _child_vm_cpus(connection: Connection, child: UUID) -> int:
    """The `session_vm_cpus` of the child's workgroup (`hub.wg`, NOT NULL): the `vm_cpus` the device state names for
    every session of that workgroup (`agent_hub.sessions.device_state`); the child was created in this transaction."""
    row = cast(
        tuple[int],
        connection.execute(
            "SELECT w.session_vm_cpus FROM hub.session s JOIN hub.wg w ON w.id = s.wg_id WHERE s.id = %s", (child,)
        ).fetchone(),
    )
    return int(row[0])


def _requested(connection: Connection, task: TaskRow, parent: Parent, request: RegistrationRequest) -> dict[str, Any]:
    """The model a new child is started for, as the arguments of `children.create_child`: the request's own (required),
    else for a subagent of an orchestrator task at any depth the organization's executor model - a preference the hub
    chose (`requested_by_role`, ADR-1012 section 4); a subagent below one whose request named its own model gets none
    and follows that one (`handling.settings.child_model`), unless a person chose the task's model, which it then runs
    on (`access.CHOSEN_MODEL`). None for a child without a model whose own combination this registration decided: that
    model belongs to the task's program."""
    decided = (_REVIEWED.get() or {}).get(request.operation_id)
    if request.child_model is None and _own_combination(decided) is not None:
        return {"requested_model": None, "requested_by_role": False}
    # the executor model only where the task's combination allows it (ADR-1027 with ADR-1012 section 4)
    known = settings.access()
    model, by_role = handling_settings.child_model(
        connection,
        task.org_id,
        parent.id,
        request.child_model,
        catalog=None if known is None else known.catalog,
        switches=None if known is None else known.features,
    )
    return {"requested_model": model, "requested_by_role": by_role}


def _with_profile(connection: Connection, request: RegistrationRequest) -> bool:
    """Whether the answer names the child's effective profile: for a registration that named one, and always for an
    orchestrator session's `subagent.request` (ADR-1012 section 2), so the runner starts the child with the child's own
    rights and never with the parent's computed profile."""
    return request.child_profile is not None or (
        request.type == SUBAGENT_REQUEST and profiles.orchestrating(connection, request.session_id)
    )


def _executor(connection: Connection, operation: UUID) -> UUID | None:
    """The central executor the hub routed the operation to (routing, step 4), None when the session's device executes
    it."""
    row = connection.execute("SELECT executor_id FROM hub.operation WHERE id = %s", (operation,)).fetchone()
    return None if row is None else cast(UUID | None, row[0])


def _captured_again(
    connection: Connection,
    request: RegistrationRequest,
    session: _Session,
    *,
    accepted: bool,
    switches: Switches,
) -> dict[str, Any]:
    """`_replay`: the task a repeated `person.request` captured (`request_task_id`), the target of a repeated
    `task.capture` (`capture`, `agent_hub.tasks.repairs.replayed`), or the note of a repeated `pull.note` and the notes
    as of now of a repeated `pull.note_list` (`note`, `agent_hub.records.notes`), nothing for every
    other registration."""
    operation = UUID(request.operation_id)
    if request.type in notes.TYPES:
        if not accepted or request.pull_note is None:
            return {}
        reader = cast(TaskRow, lock_task(connection, session.task_id))
        if request.type == notes.WRITE:
            return {NOTE: notes.replayed(connection, reader, request.pull_note, operation=operation)}
        return {NOTE: notes.listed(connection, reader, request.pull_note, switches=switches)}
    if request.type != TASK_CAPTURE:
        captured = requests.request_task(connection, operation)
        return {} if captured is None else {"request_task_id": str(captured)}
    if not accepted or request.task_capture is None:
        return {}
    task = cast(TaskRow, lock_task(connection, session.task_id))
    return {CAPTURE: repairs.replayed(connection, task, request.task_capture, operation=operation, owner=_asker(task))}


def _one(connection: Connection, query: str, params: tuple[object, ...]) -> tuple[Any, ...]:
    """The one row of a query whose row exists (the registration that stored it committed as a whole)."""
    return cast(tuple[Any, ...], connection.execute(query, params).fetchone())


def _audited(connection: Connection, org: UUID, request: RegistrationRequest, *, accepted: bool) -> tuple[Any, ...]:
    """What the audit row of the operation's decision keeps (`REPLAY_AUDIT`). An accepted operation without such a row
    passed the local check and decided nothing else (`steps.carries`): only an acceptance leaves none."""
    found = connection.execute(REPLAY_AUDIT, (org, request.operation_id, request.task_id)).fetchone()
    if found is None and accepted:
        return ("passed", *(None,) * (REPLAY_FIELDS - 1))
    return cast(tuple[Any, ...], found)


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _replay(
    connection: Connection,
    request: RegistrationRequest,
    params_event_id: str,
    session: _Session,
    now: datetime,
    *,
    switches: Switches = OFF,
    origin: str | None = None,
) -> Outcome:
    """The original decision of a repeated registration, or `409 id_conflict` for other content; an accepted
    `milestone.link_pr` or `milestone.link_task` answers the answer kept with its decision and writes nothing, an
    accepted `milestone.list` or `milestone.show` reads again (as of now, writing nothing); `switches` are the hub's
    features, which the reason of a refused light check of the CI gate reads as of now (`dispatch.replayed_refusal`),
    and with `origin`, the hub's public address, the page address of an accepted pull request write
    (`pullpage.answer`, PR-2279)."""
    operation = UUID(request.operation_id)
    row = _one(
        connection,
        "SELECT session_id, task_id, wg_id, type, created_at, dedupe_epoch, dedupe_tag, params_event_id, duplicate_of,"
        " github_identity, triggered_by, device_id, boot_key, boot_sig, org_id FROM hub.operation WHERE id = %s",
        (operation,),
    )
    decision = _one(
        connection,
        "SELECT state, error_code FROM hub.operation_transition WHERE operation_id = %s AND seq = %s",
        (operation, DECISION_SEQ),
    )
    audited = _audited(connection, row[14], request, accepted=decision[0] == "accepted")
    dedupe_given = (None, None) if request.dedupe is None else (request.dedupe.epoch, request.dedupe.tag)
    stored = (
        str(row[0]),
        str(row[1]),
        str(row[2]),
        row[3],
        row[4],
        row[5],
        row[6],
        str(row[7]),
        audited[0],
        _text(row[9]),
        _text(row[10]),
        None if row[12] is None else bytes(row[12]),
        None if row[13] is None else bytes(row[13]),
    )
    given = (
        request.session_id,
        request.task_id,
        request.wg_id,
        request.type,
        moment(request.requested_at),
        *dedupe_given,
        params_event_id,
        request.local_check,
        request.github_identity,
        request.triggered_by,
        *request.boot(),
    )
    local_error_matches = request.local_check == "passed" or tuple(decision) == ("rejected", request.error_code)
    if stored != given or not local_error_matches:
        raise HubError("id_conflict")
    _check_kept_todo(request, audited[2], switches)
    # only an accepted operation has a child: a refusal reads none (ADR-1191, DFXswiss/intern#787)
    child = children.child_of(connection, operation) if decision[0] == "accepted" else None
    announced_now = features_of(connection, row[11])  # one statement for every feature flag of the answer
    knows = compat.KNOWS_CODE in announced_now
    body = _answer(
        connection,
        decision[0],
        decision[1],
        row[8],
        child,
        with_profile=_with_profile(connection, request),
        with_access=MODEL_ACCESS_ORDER in announced_now,
        lookups=ORCHESTRATOR_LOOKUPS in announced_now,
        tools=PROFILE_TOOLS in announced_now,
        with_cpus=VM_CPUS in announced_now,
        with_program=CHILD_PROGRAM in announced_now,
        knows_outdated=knows,
        request=request,
    )
    body.update(compat.refusal_field(decision[1], request, knows=knows))
    accepted = decision[0] == "accepted"
    body.update(_captured_again(connection, request, session, accepted=accepted, switches=switches))
    # ADR-889: the start of a repeated `ci.rerun` as it stands now; nothing is ordered again
    # ADR-4767: the release a repeated `github.release_rules` stored; nothing is released again
    body.update(
        ci_operations.again(connection, request.type, session.wg_id, operation, now, accepted=accepted)
        | rulesops.again(connection, request.type, request.rules_release, UUID(request.session_id), accepted=accepted)
    )
    executor = _executor(connection, operation)
    if executor is not None:
        body["executor_id"] = str(executor)
    if decision[0] == "accepted" and request.type in mac_registration.TYPES:
        kept = mac_registration.replayed(connection, request.type, operation)
        if kept is not None:
            body["mac_booking"] = kept
    if decision[0] == "accepted":
        # one lookup: the link may have gone since (then no tag, and the device has no decision)
        found = dispatch.decide(
            connection,
            request.type,
            request.dispatch_pull,
            wg_id=session.wg_id,
            task_id=session.task_id,
            switches=switches,
        )
        body.update(dispatch.answer(found))
        # H3d (ADR-1905): the answer the first registration pinned; nothing is asked again
        body.update(_merge_replayed(connection, request, session))
    refused = dispatch.replayed_refusal(
        request.type,
        request.dispatch_pull,
        (str(decision[0]), decision[1]),
        lambda: dispatch.light_allowed(connection, switches, session.task_id),
        lambda facts: dispatch.matched(connection, facts, wg_id=session.wg_id, task_id=session.task_id) is not None,
    )
    body.update(dispatch.refused_field(refused))
    outcome = (str(decision[0]), decision[1])
    body.update(
        rerun.replayed(
            connection, request.type, request.rerun_target, outcome, org=session.org_id, features=announced_now
        )
    )
    if decision[0] == "accepted":
        body.update(readying.answer(request.type, request.ready_target))
        # PR-2279: the page address as the facts give it now
        body.update(
            pullpage.answer(
                connection, request.type, request.pull_page, org=session.org_id, switches=switches, origin=origin
            )
        )
    readied = readying.replayed_reason(
        connection,
        request.type,
        request.ready_target,
        (str(decision[0]), decision[1]),
        org=session.org_id,
        wg_id=session.wg_id,
        task_id=session.task_id,
        switches=switches,
        now=now,
    )
    # H3f, H3g, H3h and H3b: exactly what the registration decided, kept with its audit row (`_kept_answers`)
    body.update(readying.refused_field(readied) | _kept_answers(audited, request, announced_now))
    notices: list[Notification] = []
    if decision[0] == "accepted" and request.type in milestone_ops.LINKS:
        # a link is never made twice: the repetition answers what the first registration answered
        body["milestone"] = milestone_ops.kept(connection, operation)
    elif decision[0] == "accepted" and request.type in milestone_ops.TYPES:
        task = cast(TaskRow, lock_task(connection, session.task_id))
        person = on_behalf_of(connection, task.org_id, row[10])
        body["milestone"], notices = _milestone_work(
            connection, request, task, session=(UUID(request.session_id), session.depth), person=person, now=now
        )
    body.update(
        _replayed_todo_field(
            connection,
            request,
            str(decision[0]),
            task_id=session.task_id,
            switches=switches,
            kept_refused=audited[3],
        )
    )
    # ADR-820 (WP-00): a repetition names the registered fields of the later work packages as the first answer did
    decisions.operation_fields(
        decisions.OperationDecisionRequest(
            connection=connection,
            device_id=row[11],
            operation_id=operation,
            operation_type=request.type,
            state=str(decision[0]),
            task_id=row[1],
            now=now,
        ),
        body,
    )
    unchanged()
    return Outcome({**body, "replayed": True}, notices=notices)


def _limits(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    *,
    now: datetime,
    subagent_limits: SubagentLimits,
) -> str | None:
    """H4: the error code of an exceeded limit of the type, None within the limits."""
    if request.type in MAIN_ONLY:
        return "rights_denied" if parent.depth > 0 else None
    if request.type != SUBAGENT_REQUEST:
        return None
    exceeded = limits.subagent_limit(connection, task.id, parent.depth, subagent_limits)
    if exceeded is not None:
        return exceeded
    budget = limits.BudgetRequest(connection=connection, org_id=task.org_id, session_id=parent.id, now=now)
    verdict = limits.budget_check(budget)
    if verdict is True:
        return None
    return verdict if isinstance(verdict, str) else "budget_exceeded"


def _identity_allowed(connection: Connection, request: RegistrationRequest, task: TaskRow) -> bool:
    """H2a (module docstring)."""
    if request.github_identity is not None:
        return identities.usable_by(connection, request.github_identity, task.owner_id, org_id=task.org_id)
    if not request.type.startswith(GITHUB_PREFIX) or request.type in IDENTITY_FREE:
        return True
    chosen = cast(
        tuple[UUID | None, UUID | None],
        connection.execute(
            "SELECT s.github_identity, t.github_identity FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
            " WHERE s.id = %s",
            (request.session_id,),
        ).fetchone(),
    )
    return chosen == (None, None) and not identities.has_default(connection, task.org_id, task.wg_id)


def _profile_allowed(connection: Connection, request: RegistrationRequest, task: TaskRow) -> bool:
    """H2b (module docstring)."""
    profile = profiles.effective(connection, request.session_id)
    if not profile_model.allows(profile, request.type):
        return False
    if request.type != SUBAGENT_REQUEST or request.child_profile is None:
        return True
    if request.child_profile in profile_model.ASSIGNED_ONLY_BY_THE_PLATFORM:
        return False  # only a hosted orchestrator's creation or a task's handling gives them
    child = profiles.resolve(connection, task.org_id, task.wg_id, request.child_profile)
    # an orchestrator session's children are bound by its ceiling, not by its own computed profile (ADR-1012 §2); who
    # may open or change a pull request may also start its reviewer (ADR-094 §1, amendment of 2027-01-02)
    return child is not None and profile_model.may_start(
        child, profiles.effective(connection, request.session_id, computed=False)
    )


def _type_refusal(
    connection: Connection, request: RegistrationRequest, device: UUID, features: Switches, *, wg_id: UUID
) -> str | None:
    """H3, H3a, H3b and H3c (module docstring): `unknown_type` (also a type of a feature that is off here),
    `label_forbidden` or `runner_outdated` (`labels.refusal`), `review_duplicate` or `params_invalid`
    (`reviews.refusal`; the latter only for a `device` that announced `review.once`), the marker `reviews.ENDED` of a
    review comment the record replaces while `records_decide` is on (`reviews.ended`; `register` writes it as
    `params_invalid` with the flag `review_ended`), `merge_release_base` or `runner_outdated` (`releases.refusal`), None
    when all pass."""
    if request.type not in OPERATION_TYPES:
        return "unknown_type"
    if request.type in FEATURE_TYPES and not features.enabled(FEATURE_TYPES[request.type]):
        return "unknown_type"
    refused = labels.refusal(request.type, request.label_ci)
    if refused is None and request.type in reviews.REVIEW_TYPES:
        refused = reviews.refusal(
            request.type,
            request.review_once,
            announced=announced(connection, device, REVIEW_ONCE),
            classes=features.enabled(FINDING_CLASSES),  # ADR-2294: the shape of the merge signal
        )
        facts, records = request.review_once, features.enabled(RECORDS_DECIDE)
        if refused is None and reviews.ended(connection, request.type, facts, wg_id=wg_id, records=records):
            refused = reviews.ENDED
    return refused or releases.refusal(request.type, request.merge_release, request.merge_target)


def _refusal(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    session_state: str,
    parent: Parent,
    now: datetime,
    subagent_limits: SubagentLimits,
    features: Switches,
) -> tuple[str, str | None] | None:
    """The refusal of checks H1-H4 (module docstring, step 4), None when they pass."""
    if session_state in FINAL or task.state == CLOSED:
        return "denied", "rights_denied"
    if request.local_check == "rejected":
        return "rejected", request.error_code
    if not rights.can(connection, task.owner_id, rights.WG_WRITE, wg_id=task.wg_id):
        return "denied", "rights_denied"
    # ADR-1882 as amended on 2026-12-23: a review child of the second program is bounded by its `review` profile exactly
    # like a first-program review subagent - no scope of its own
    if not (_identity_allowed(connection, request, task) and _profile_allowed(connection, request, task)):
        return "denied", "rights_denied"
    refused_type = _type_refusal(connection, request, parent.device_id, features, wg_id=task.wg_id)
    if refused_type is not None:
        return "rejected", refused_type
    exceeded = _limits(connection, request, task, parent, now=now, subagent_limits=subagent_limits)
    return None if exceeded is None else ("denied", exceeded)


def _person_refusal(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    entry: repairs.Entry | None,
    switches: Switches,
) -> tuple[str, str] | None:
    """H4a: whatever turns to a person (`HUMAN_TYPES`: `human.question`, `human.approval`, `person.request`) is
    `rejected` `question_needs_reason`, whatever its reason and whatever the switch `work_through` (ADR-2911 as amended
    by #3282): the session does the work; H4b: a
    `milestone.*` type without its clear field, or with one of another type, is `rejected` `params_invalid`
    (ADR-1049 section 8, `agent_hub.milestones.operations.refusal`); so is a `task.todo_*` type, and a `task.todo_drop`
    is `denied` `rights_denied` - only a person drops a to-do (`agent_hub.records.operations.refusal`); a `task.capture`
    without its entry, for a target it may not name or beyond the bound of its task is refused by
    `agent_hub.tasks.repairs.refusal`, which judges the `entry` the registration read once, and a `pull.note` or
    `pull.note_list` without its pull request or for one the hub keeps no row of by `agent_hub.records.notes.refusal`;
    a `ci.rerun` without its field is `rejected` `params_invalid` (`agent_hub.cistart.operations.refusal`), and a
    `github.release_rules` is denied to every session but a hosted orchestrator's
    (`agent_hub.personacts.rulesops.refusal`, ADR-4767).
    """
    if request.type in HUMAN_TYPES:
        return "rejected", QUESTION_REFUSED
    refused_milestone = milestone_ops.refusal(request.type, request.milestone_query, request.milestone_link)
    if refused_milestone is not None:
        return "rejected", refused_milestone
    refused_todo = todo_ops.refusal(request.type, request.task_todo)
    if refused_todo is not None:
        return refused_todo
    if request.type == TASK_CAPTURE:
        return repairs.refusal(connection, request.task_capture, entry, task)
    if request.type in notes.TYPES:
        return notes.refusal(connection, request.type, request.pull_note, task, switches)
    return ci_operations.refusal(request.type, request.ci_rerun) or rulesops.refusal(
        connection, request.type, request.rules_release, UUID(request.session_id)
    )


def _answer_capture(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    task: TaskRow,
    entry: repairs.Entry | None,
    *,
    accepted: bool,
    parent: Parent,
    now: datetime,
    switches: Switches,
    chosen: tuple[combinations.Combination | None, str | None],
) -> None:
    """An accepted `task.capture` answers the entry's open target, else the one it assigns (ADR-2778). `chosen`:
    what a captured task runs (`requests.combination`)."""
    if not accepted or request.type != TASK_CAPTURE:
        return
    by: dict[str, Any] = {
        "operation": UUID(request.operation_id),
        "session": parent.id,
        "device": parent.device_id,
        "owner": _asker(task),
        "now": now,
        "effects": outcome.effects,
        "switches": switches,
        "depth": parent.depth,
        "chosen": chosen,
    }
    # the refusal checks required the field of the type and its entry
    capture = cast(repairs.TaskCapture, request.task_capture)
    outcome.body[CAPTURE] = repairs.assign(connection, task, capture, cast(repairs.Entry, entry), **by)


def _answer_note(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    parent: Parent,
    now: datetime,
    switches: Switches,
) -> None:
    """An accepted `pull.note` stores its note and tells the responsible task's device, a `pull.note_list` answers a
    page of the notes (ADR-2925, `agent_hub.records.notes`); the refusal checks required the field."""
    if request.type not in notes.TYPES:
        return
    named = cast(notes.PullNote, request.pull_note)
    if request.type == notes.LIST:
        outcome.body[NOTE] = notes.listed(connection, task, named, switches=switches)
        return
    outcome.body[NOTE] = notes.write(
        connection,
        task,
        named,
        operation=UUID(request.operation_id),
        session=parent.id,
        now=now,
        effects=outcome.effects,
        switches=switches,
    )


def _answer_milestone(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    accepted: bool,
    parent: Parent,
    person: UUID | None,
    now: datetime,
) -> None:
    """An accepted `milestone.*` answers its work (`milestone`) and publishes its notifications after the commit; the
    answer of a link is kept for a repetition (`agent_hub.milestones.operations.keep`)."""
    if accepted and request.type in milestone_ops.TYPES:
        outcome.body["milestone"], outcome.notices = _milestone_work(
            connection, request, task, session=(parent.id, parent.depth), person=person, now=now
        )
        if request.type in milestone_ops.LINKS:
            link = cast(milestone_ops.MilestoneLink, request.milestone_link)  # the refusal checks required it
            milestone_ops.keep(connection, UUID(request.operation_id), link, outcome.body["milestone"], now)


def _milestone_work(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    session: tuple[UUID, int],
    person: UUID | None,
    now: datetime,
) -> tuple[dict[str, Any], list[Notification]]:
    """The work of an accepted `milestone.*` (ADR-1049 section 8, `agent_hub.milestones.operations`): as the task
    owner, audited with the requesting session (`session`: its ID and depth) as actor on behalf of `person`."""
    found = milestone_ops.Session(
        org_id=task.org_id,
        task_id=task.id,
        owner_id=_asker(task),
        session_id=session[0],
        actor_kind=agent_kind(session[1]),
        on_behalf_of=person,
    )
    return milestone_ops.perform(
        connection, request.type, found, query=request.milestone_query, link=request.milestone_link, now=now
    )


def _check_kept_todo(request: RegistrationRequest, kept_todo: str | None, switches: Switches) -> None:
    """`_replay`: an accepted to-do registration kept the digest of its clear field (`todo_ops.fingerprint`) in its
    audit row; another field, or none, is other content (`409 id_conflict`); a row without it (written before) is
    checked by the to-do's facts (`todo_ops.replayed`). A field of a form its type cannot have stays the protocol error
    it is (`replay_refusal`), checked first. Reads nothing."""
    if kept_todo is None:
        return
    if request.task_todo is not None and switches.enabled(TASK_TODOS):
        malformed = todo_ops.replay_refusal(request.type, request.task_todo)
        if malformed is not None:
            raise malformed
    if kept_todo != todo_ops.fingerprint(request.type, request.task_todo):
        raise HubError("id_conflict")


def _kept_answers(audited: tuple[Any, ...], request: RegistrationRequest, features: Container[str]) -> dict[str, Any]:
    """The answers a repetition gives again from the replay's one audit read (`REPLAY_AUDIT`): what H3f, H3g and H3h
    decided, under the field of the record (`review_records.outcome`; the fields of `review_records.ANSWERS` in their
    order) with what its row keeps beside it (`review_records.NOTES`), and the end of a review comment as H3b decided
    it, to a device whose parser takes the flag (its announced `features`, `reviews.ended_field`)."""
    answers = len(review_records.ANSWERS)
    kept = dict(zip(review_records.ANSWERS, (audited[1], *audited[4 : answers + 3]), strict=True))
    notes = dict(zip(review_records.NOTES, audited[answers + 4 :], strict=True))
    found = review_records.replayed(kept, notes, details=_reads_details(request))
    return found | reviews.ended_field(audited[answers + 3] == "true", announced=REVIEW_ENDED in features)


def _reads_details(request: RegistrationRequest) -> bool:
    """Whether the runner reads what the answer to a review record or a visual one names beside its outcome
    (`RecordFacts.details`, `VisualFacts.details`)."""
    given = request.review_record or request.visual_record
    return given is not None and given.details is True


def _replayed_todo_field(
    connection: Connection,
    request: RegistrationRequest,
    state: str,
    *,
    task_id: UUID,
    switches: Switches,
    kept_refused: str | None,
) -> dict[str, Any]:
    """`_replay`: `{todo}` of a repeated accepted registration with `task_todo`, else nothing. A to-do is never written
    twice: the repetition answers it as it stands (`agent_hub.records.operations`), by what this operation's own work
    did as its audit row kept it (`kept_refused`, the text of `task_todo_refused`; None on a row written before)."""
    if state != "accepted" or request.task_todo is None:
        return {}
    first_refused = None if kept_refused is None else kept_refused == "true"
    replayed_todo = _replayed_todo(connection, request, task_id, switches, first_refused=first_refused)
    return {} if replayed_todo is None else {"todo": replayed_todo}


def _replayed_todo(
    connection: Connection,
    request: RegistrationRequest,
    task_id: UUID,
    switches: Switches,
    *,
    first_refused: bool | None,
) -> dict[str, Any] | None:
    """The `todo` answer of a repeated accepted registration, writing nothing (`agent_hub.records.operations`). Like the
    type gate (H3), it reads nothing while the switch `task_todos` is off: the types are unknown then, and so is the
    field of `task.complete`. A field that does not fit the type is refused before any read (`replay_refusal`);
    `first_refused`: whether this operation's work was refused, as its audit row kept it (`todo_ops.refused`), None on
    a row written before."""
    field = cast(todo_ops.TaskTodo, request.task_todo)
    kind = request.type
    if not switches.enabled(TASK_TODOS) or (kind not in todo_ops.WORK and kind != todo_ops.COMPLETE):
        return None
    refused = todo_ops.replay_refusal(kind, field)
    if refused is not None:
        raise refused
    task = cast(TaskRow, lock_task(connection, task_id))
    return todo_ops.replayed(
        connection,
        kind,
        task,
        field,
        operation=UUID(request.operation_id),
        session=UUID(request.session_id),
        first_refused=first_refused,
        beyond=outside.on(switches),
    )


def _todo_work(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    parent: Parent,
    person: UUID | None,
    now: datetime,
    switches: Switches = OFF,
) -> dict[str, Any] | None:
    """The work of an accepted `task.todo_list`, `task.todo_add` or `task.todo_done` (`todo_ops.perform`), done before
    the operation's audit row `operation.accepted`, which keeps whether it was refused (`todo_ops.refused`) for a
    repetition; None for every other type. `switches`: a `task.todo_done` may name a pull request outside the core
    repositories while `pull_records_all_repositories` is on (`agent_hub.records.outside.on`)."""
    field = request.task_todo
    if field is None or request.type not in todo_ops.WORK:
        return None
    session = todo_ops.Session(
        task=task, session_id=parent.id, actor_kind=agent_kind(parent.depth), on_behalf_of=person
    )
    return todo_ops.perform(
        connection,
        request.type,
        session,
        field,
        operation=UUID(request.operation_id),
        now=now,
        beyond=outside.on(switches),
        count_contained=contained.on(switches),
    )


def _answer_todo(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    task: TaskRow,
    worked: dict[str, Any] | None,
    *,
    switches: Switches,
) -> None:
    """An accepted `task.todo_list`, `task.todo_add` or `task.todo_done` answers its work (`todo`, `worked` by
    `_todo_work`); an accepted `task.complete` with `task_todo` answers the refusal while the task has open to-dos and
    the switch `task_todos` is on - the type is unknown while it is off, and so is the second condition
    (`agent_hub.records.operations`)."""
    if worked is not None:
        outcome.body["todo"] = worked
    elif request.task_todo is not None and request.type == todo_ops.COMPLETE and switches.enabled(TASK_TODOS):
        held = todo_ops.held(connection, task)
        if held is not None:
            outcome.body["todo"] = held


def _combination_refusal(connection: Connection, request: RegistrationRequest, task: TaskRow) -> tuple[str, str] | None:
    """H4b: a `subagent.request` of a task pinned to a combination (ADR-1027 section 6) that names a model outside the
    combination is `rejected` `params_invalid` - the child runs the pinned program, family and access kind, only a
    model of them (`combinations.model_allowed`); naming a program, family or kind is no parameter of the type at all
    (the contract refuses it). A task without a pin (or while the pin does not hold) refuses a model that no access
    kind of the hub's catalog offers (`ModelCatalog.offered`), whatever the child's profile, `rejected`
    `model_not_allowed`: the hub alone judges a subagent's model, the runner checks only its syntax (rule E-76, ADR-1882
    amendment of 2026-12-22), and only the reviewer the hub decided leaves the catalog. None for every other
    request."""
    known = settings.access()
    if request.type != SUBAGENT_REQUEST or known is None:
        return None
    held = pinning.effective(pinning.of_task(connection, task.id), known.features).combination
    # ADR-1882: a review subagent of the accepted second program for a first-program task has its own combination
    reviewed = _review_decision(connection, request, task, held, known.features)
    if isinstance(reviewed, review_child.Refused):
        return _reviewer_refusal(reviewed, held)
    if _own_combination(reviewed) is not None:
        return None
    # a fallback (ADR-1882 amendment of 2026-12-23) carries the base's `review2_model` in the request already
    # (`_review_fallback`): the ordinary checks below judge that model under the pin of a first-program task
    if held is not None and combinations.limit(held.program, depth=1, profile=False, continues=False) is not None:
        # ADR-1027 section 13 (detail `subagents`): the third program runs no subagent yet - refused before any device
        # is asked, never a child that would fail at its guest; the first and the second program run them (the
        # owner's decision of 2026-12-14, `combinations.FULL_PROGRAMS`): the child is a new session of the task's
        # program at depth + 1
        return "rejected", combinations.UNAVAILABLE
    return None if request.child_model is None else _model_refusal(known.catalog, held, str(request.child_model))


def _model_refusal(catalog: ModelCatalog, held: combinations.Combination | None, model: str) -> tuple[str, str] | None:
    """The refusal of the `model` a `subagent.request` names, None for an allowed one (`_combination_refusal`)."""
    if held is None:
        # ADR-1882 amendment of 2026-12-22: the runner judges no model, so a task without a pin takes only a model the
        # hub's catalog offers for some access kind - for every profile, as the runner's catalog check did before
        return None if catalog.offered(model) else _refuse_child(child_refusal.not_offered(catalog))
    if combinations.model_allowed(catalog, held, model):
        return None
    return _refuse_child(child_refusal.outside(catalog, held))


def _reviewer_refusal(reviewed: review_child.Refused, held: combinations.Combination | None) -> tuple[str, str]:
    """The refusal of a reviewer; the answer names the program of a Review 1 no device opens an access of
    (`_review_1`)."""
    if reviewed.program is None or held is None:
        return "rejected", combinations.UNAVAILABLE
    return _refuse_child(child_refusal.Refused(child_refusal.IMPLEMENTER, reviewed.program, held.kind))


_CHILD_REFUSED: ContextVar[child_refusal.Refused | None] = ContextVar("child_refused", default=None)
"""Why H4b refused the `subagent.request` of the registration under way (`_refuse_child`), for its answer."""


def _refuse_child(refused: child_refusal.Refused) -> tuple[str, str]:
    """The decision of a refusal of H4b, whose reason the answer names (`child_refusal.field`)."""
    _CHILD_REFUSED.set(refused)
    return refused.decision


def _review_decision(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    held: combinations.Combination | None,
    features: Switches,
    *,
    now: datetime | None = None,
) -> Reviewed:
    """H4b, ADR-1882 (`agent_hub.agents.review_child.decide`): the own combination of a review subagent of the second
    program for a first-program task while its preferred model is in effect (`policy.in_effect`, ADR-1932 section 2),
    its fallback to the base's `review2_model` (amendment of 2026-12-23), its refusal, or None for every other
    request; for a Review 1, which names no model, the program of the implementer (`_review_1`)."""
    if request.type != SUBAGENT_REQUEST:
        return None
    # decided once per registration (`_REVIEWED`): the check H4b, the child's placement and its creation reuse it
    kept = _REVIEWED.get()
    if kept is not None and request.operation_id in kept:
        return kept[request.operation_id]
    found: Reviewed
    if implementer.names_none(request.child_profile, request.child_model):
        found = None if now is None else _review_1(connection, request, task, held, now=now)
    else:
        found = review_child.decide(
            connection,
            task_id=task.id,
            owner=task.owner_id,
            held=held,
            profile=request.child_profile,
            model=None if request.child_model is None else str(request.child_model),
            features=features,
            org=task.org_id,
            wg=task.wg_id,
            now=now,
        )
    if kept is not None:
        kept[request.operation_id] = found
    return found


def _review_1(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    held: combinations.Combination | None,
    *,
    now: datetime,
) -> combinations.Combination | review_child.Refused | implementer.OnTask | None:
    """The program of a Review 1 (`agent_hub.agents.implementer`, ADR-4487): `TASKS` while the implementer runs the
    task's program, else the reviewer's own combination with the implementer's one, or its refusal while no device opens
    an access of that program. None for a task whose program nobody chose anew for its subagents."""
    known = settings.access()
    if known is None or held is None or not held.by_hub:
        return None
    program = implementer.program_of(
        connection, wg=task.wg_id, task=task.id, asking=UUID(request.session_id), pull=request.review_pull, now=now
    )
    if program == held.program:
        return implementer.TASKS
    if program not in combinations.FULL_PROGRAMS:  # the implementer of another task's pull request on the third one
        return review_child.Refused(combinations.SUBAGENTS, program)
    asked = choice.Asked(
        user=task.owner_id,
        org=task.org_id,
        wg=task.wg_id,
        root_key=known.root_key,
        now=now,
        admin_on=known.features.enabled(ADMIN_PRIVATE_ACCESSES),
    )
    found = choice.on_program(connection, asked, program, held.kind)
    return review_child.Refused(combinations.CREDENTIAL, program) if found is None else found


Reviewed = (
    combinations.Combination
    | review_child.Kept
    | review_child.Refused
    | review2_fallback.Fallback
    | implementer.OnTask
    | None
)
"""The review-child decision of a registration (`_review_decision`)."""


def _own_combination(reviewed: Reviewed) -> combinations.Combination | None:
    """The own combination the decision gives the child: the reviewer's, or that of its fallback for a task of the
    preferred model's program (`review2_fallback.Fallback.combination`)."""
    if isinstance(reviewed, review2_fallback.Fallback):
        return reviewed.combination
    return reviewed if isinstance(reviewed, combinations.Combination) else None


_REVIEWED: ContextVar[dict[str, Reviewed] | None] = ContextVar("reviewed", default=None)
"""The review-child decision of the registration under way, by operation (`_review_decision`, ADR-1882): `register`
starts each registration with an empty one, so the decision and its reads (the task's production logs, the owner's
records) run once per registration, never across two."""


def _review_fallback(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    *,
    now: datetime,
    announced: frozenset[str],
) -> RegistrationRequest:
    """The request as the hub decides it (ADR-1882 amendment of 2026-12-23, `agent_hub.agents.review2_fallback`): a
    review subagent whose preferred model cannot be used for the task - one of the reasons of `review_child.decide`,
    or no device that could ever start the reviewer on its access (`no_device`, `placement.startable` of the placement
    of `_place`, kept for `_child_placement`; the same for one that runs its task's program, `review_child.Kept`) -
    asks for the base's `review2_model` instead, so every check of
    `_decide`, the placement and the child take that model under the task's own pin; every other request unchanged. A
    reviewer whose devices are closed for new sessions, offline or full now keeps the preferred model and waits as any
    child. A parent's device that has not
    announced `model.access_order` would start a child it keeps on the request's own model rather than on the hub's
    (`_answer`, `child_model`), so such a fallback is refused `combination_unavailable` instead, as before the
    amendment."""
    known = settings.access()
    if request.type != SUBAGENT_REQUEST or known is None:
        return request
    held = pinning.effective(pinning.of_task(connection, task.id), known.features).combination
    found = _review_decision(connection, request, task, held, known.features, now=now)
    if request.child_model is None:
        return request  # a Review 1 has no other model to fall back to: `_child_placement` places it
    kept = found.access if isinstance(found, review_child.Kept) and found.access.devices is not None else None
    if kept is not None or (isinstance(found, combinations.Combination) and found.further):
        device = _place(connection, task, parent, request, now=now, reviewer=_own_combination(found), kept=kept)
        # a state of the moment (closed for new sessions, offline, full) never decides the model: the reviewer keeps
        # its own and waits, or is denied at a bound on waiting children, as any child (`_child_placement`)
        if device is not None and placement.startable(device):
            _placed()[request.operation_id] = device
            return request
        found = _no_device(connection, request, task, kept, known.features, now=now)
    if not isinstance(found, review2_fallback.Fallback):
        return request
    return _fall_back(request, found, announced)


def _no_device(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    kept: combinations.Combination | None,
    features: Switches,
    *,
    now: datetime,
) -> review2_fallback.Fallback:
    """The fallback of a reviewer of the preferred model that no device could ever start (reason `no_device`); only for
    a request `review_child.decide` found an access for, whose model is a preferred Review 2 model. `kept`: the
    reviewer ran its task's own combination, whose pin does not allow the base's model (`review_child.on_first`)."""
    model = str(request.child_model)
    program, base_model = cast(tuple[str, str], review_child.preferred_of(model))
    own = None
    if kept is not None:
        own = review_child.on_first(
            connection,
            kept,
            task=task.id,
            owner=task.owner_id,
            org=task.org_id,
            wg=task.wg_id,
            model=base_model,
            now=now,
            admin_on=features.enabled(ADMIN_PRIVATE_ACCESSES),
        )
    return review2_fallback.Fallback(
        model=base_model, preferred=model, program=program, reason=review2_fallback.NO_DEVICE, combination=own
    )


_PLACED: ContextVar[dict[str, UUID | placement.Waits] | None] = ContextVar("placed", default=None)
"""The device `_review_fallback` found for the reviewer of the registration under way, or its wait for one, by
operation: `_child_placement` reuses it, so a reviewer is placed once per registration."""


def _fresh_review() -> None:
    """Start a registration with no review-child decision (`_REVIEWED`), no placed reviewer (`_PLACED`) and no refusal
    of H4b (`_CHILD_REFUSED`)."""
    _REVIEWED.set({})
    _PLACED.set({})
    _CHILD_REFUSED.set(None)


def _placed() -> dict[str, UUID | placement.Waits]:
    """The reviewers placed in the registration under way (`_PLACED`, set by `register` through `_fresh_review`)."""
    return cast(dict[str, UUID | placement.Waits], _PLACED.get())


def _fall_back(
    request: RegistrationRequest, fallback: review2_fallback.Fallback, announced: frozenset[str]
) -> RegistrationRequest:
    """The request on the fallback's model (`_review_fallback`), kept as this registration's decision (`_REVIEWED`,
    set by `register` through `_fresh_review`); a refusal where the parent's device would not start the child on
    it."""
    kept = cast(dict[str, Reviewed], _REVIEWED.get())
    if MODEL_ACCESS_ORDER not in announced:
        kept[request.operation_id] = review_child.Refused(fallback.reason)
        return request
    kept[request.operation_id] = fallback
    return request.model_copy(update={"child_model": fallback.model})


def _device_facts(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    *,
    now: datetime,
    switches: Switches = OFF,
    responsible: UUID | None = None,
) -> tuple[frozenset[str], RegistrationRequest, readying.Decision | None, review_records.Decision | None]:
    """The features the parent's device announced (one statement with its runner version), the request as the hub
    decides it (`_review_fallback`, ADR-1882 amendment of 2026-12-23), the decision of H3e (`_ready_decision`) and the
    one of the record the registration names (`_record_decision`; `responsible` the task H3f holds beside the
    session's, `review_records.responsible`), each decided once and reused for the refusal and the answer (ADR-1191)."""
    announced, running = features_and_version(connection, parent.device_id)
    decided = _review_fallback(connection, request, task, parent, now=now, announced=announced)
    readied = _ready_decision(connection, decided, task, announced, running, switches=switches, now=now)
    recorded = _record_decision(
        connection, decided, task, parent, switches=switches, running=running, now=now, responsible=responsible
    )
    return announced, decided, readied, recorded


def _record_decision(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    *,
    switches: Switches,
    running: int | None,
    now: datetime,
    responsible: UUID | None = None,
) -> review_records.Decision | None:
    """The decision on the one record a registration names (`RegistrationRequest.records`), by its kind: H3f
    (`review_records.decide`, a review record, only with `pull_records`), H3g (`local_ci_records.decide`, a local CI
    record with the runner version read here), H3h (`notice_records.decide_for`, a session's notice record) and H3f
    (release) (`release_records.decide`, a release record) and H3f of the kind `visual_review`
    (`review_records.decide_visual`, `review_records.decide_comment`), each only while its kind is on
    (`agent_hub.records.kinds`), and a comment without a record (`review_records.decide_plain`, ADR-2925); None when it
    names none or its kind is off. H3f (release) comes first and decides every `github.comment` of the task of a started
    review, whatever it names and whatever the switches say."""
    org, wg, session = task.org_id, task.wg_id, parent.id
    deciders: tuple[Callable[[], review_records.Decision | None], ...] = (
        lambda: release_records.decide(
            connection,
            request.type,
            request.release_record,
            switches=switches,
            org=org,
            task=task.id,
            session=session,
            main=parent.depth == 0,
            now=now,
        ),
        lambda: review_records.decide(
            connection,
            request.type,
            request.review_record,
            switches=switches,
            org=org,
            wg=wg,
            task=task.id,
            session=session,
            now=now,
            operation=UUID(request.operation_id),
            held=responsible,
        ),
        lambda: local_ci_records.decide(
            connection,
            request.type,
            request.local_ci_record,
            switches=switches,
            org=org,
            wg=wg,
            task=task.id,
            session=session,
            running=running,
            now=now,
        ),
        lambda: notice_records.decide_for(
            connection,
            request.type,
            request.notice_record,
            switches=switches,
            org=org,
            task=task.id,
            session=session,
            now=now,
        ),
        lambda: review_records.decide_visual(
            connection,
            request.type,
            request.visual_record,
            switches=switches,
            org=org,
            wg=wg,
            task=task.id,
            session=session,
            now=now,
            operation=UUID(request.operation_id),
        ),
        lambda: review_records.decide_comment(
            connection, request.type, request.visual_comment, switches=switches, org=org
        ),
        lambda: review_records.decide_plain(connection, request.type, request.plain_comment, org=org),
    )
    return next((found for found in (decide() for decide in deciders) if found is not None), None)


class _Recorded(NamedTuple):
    """What the check of the registration's record decided for the decision written: the record's field, its
    `review_records.outcome` (None: it decided nothing) and what the audit row keeps beside it
    (`review_records.Decision.notes`)."""

    field: str = review_records.FIELD
    outcome: str | None = None
    notes: Mapping[str, str] = {}

    @classmethod
    def of(cls, decision: review_records.Decision | None, *, state: str, refused: bool) -> _Recorded:
        found = review_records.outcome(decision, state=state, refused=refused)
        if decision is None:
            return cls()
        return cls(decision.field, found, {} if found is None else decision.notes())


def _refused_fields(
    decision: tuple[str, str | None],
    dispatched: dispatch.Decision | None,
    readied: readying.Decision | None,
    recorded: _Recorded,
    *,
    details: bool,
) -> dict[str, Any]:
    """The reasons the answer names: of a refusal of H4c and H3e with their code (`rights_denied`), and what the
    record's check decided (`recorded`: the field's answer, also with an accepted verdict, comment or update; `details`,
    `_reads_details`)."""
    found = review_records.field(recorded.outcome, recorded.field, recorded.notes, details=details)
    if decision == ("rejected", dispatch.CODE):
        found.update(dispatch.refused_field(dispatched) | readying.refused_field(readied))
    return found


def _keep_fallback(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    child: UUID | None,
    *,
    now: datetime,
    operation: UUID,
) -> None:
    """Keep the fallback this registration decided (`fallback_of`) once its child exists: the reviewer runs the base's
    model, and the task keeps why (ADR-1882 amendment of 2026-12-23, `review2_fallback.record`)."""
    fallen = fallback_of(request)
    if fallen is not None and child is not None:
        review2_fallback.record(connection, task.id, fallen, now, operation)


def fallback_of(request: RegistrationRequest) -> review2_fallback.Fallback | None:
    """The fallback this registration decided for `request` (`_review_fallback`, `_child_placement`), None without
    one."""
    kept = _REVIEWED.get()
    found = None if kept is None else kept.get(request.operation_id)
    return found if isinstance(found, review2_fallback.Fallback) else None


def _review_child(
    connection: Connection, request: RegistrationRequest, task: TaskRow
) -> combinations.Combination | None:
    """The own combination of the child of an accepted `subagent.request` (`_review_decision`), None for an ordinary
    child; read again where the child is placed and created, in the registration's transaction."""
    return _own_combination(_reviewed(connection, request, task))


def _reviewed(connection: Connection, request: RegistrationRequest, task: TaskRow) -> Reviewed:
    """The review-child decision of an accepted `subagent.request` (`_review_decision`)."""
    known = settings.access()
    if request.type != SUBAGENT_REQUEST or known is None:
        return None
    kept = _REVIEWED.get()
    if kept is not None and request.operation_id in kept:
        return kept[request.operation_id]  # decided already: the task's pin is not read for it again (ADR-1191)
    held = pinning.effective(pinning.of_task(connection, task.id), known.features).combination
    return _review_decision(connection, request, task, held, known.features)


def _dispatch_refusal(dispatched: dispatch.Decision | None) -> tuple[str, str] | None:
    """H4c (module docstring, `agent_hub.operations.dispatch.decide`, computed once per registration): a
    `github.workflow_dispatch` whose branch is the head of no open pull request of the task, or whose workflow file
    differs from the default branch's, is `rejected`."""
    return None if dispatched is None or dispatched.code is None else ("rejected", dispatched.code)


def _asker(task: TaskRow) -> UUID:
    """The person a session asks as: the task owner - the agent acts as the agent of its task (KONZEPT E-72, ADR-636);
    the person of the turn (`triggered_by`, for a typed turn a guess) is named in the audit only and owns nothing."""
    return task.owner_id


def _decide(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    *,
    session_state: str,
    parent: Parent,
    now: datetime,
    subagent_limits: SubagentLimits,
    features: Switches,
    dispatched: dispatch.Decision | None = None,
    rerun_refused: str | None = None,
    readied: readying.Decision | None = None,
    recorded: review_records.Decision | None = None,
    entry: repairs.Entry | None = None,
) -> tuple[str, str | None, dedupe.Held | None, bool]:
    """The decision of checks H1-H6 (module docstring, step 4); `dispatched` is the decision of H4c, `rerun_refused`
    the reason of H4d's refusal (`agent_hub.operations.rerun`), `readied` the
    one of H3e (Ready, `agent_hub.operations.readying`), `recorded` the one of H3f (a review record,
    `agent_hub.operations.review_records`), `entry` the entry of a `task.capture` (H4a). The last element
    says whether H3f itself refused (an earlier check that refuses with the same code names no reason of H3f)."""
    refused = _refusal(
        connection,
        request,
        task,
        session_state=session_state,
        parent=parent,
        now=now,
        subagent_limits=subagent_limits,
        features=features,
    )
    if refused is None:
        refused = _person_refusal(connection, request, task, entry=entry, switches=features)
    if refused is None:
        refused = _combination_refusal(connection, request, task)
    if refused is None:
        refused = _dispatch_refusal(dispatched)
    if refused is None and rerun_refused is not None:
        refused = ("rejected", rerun.CODE)
    if refused is None:
        refused = readying.refusal(readied)
    if refused is not None:
        return refused[0], refused[1], None, False
    held = None
    if request.dedupe is not None and not (recorded is not None and recorded.slotless):
        slot = dedupe.Slot(wg_id=task.wg_id, epoch=request.dedupe.epoch, tag=request.dedupe.tag)
        held = dedupe.claim(connection, slot, UUID(request.operation_id), now + window(request.type), now)
    if held is not None:
        return "duplicate", None, held, False
    # H3f after the slot: a repetition of the same verdict under a new operation ID is its holder's duplicate, never
    # `review_recorded`; a refusal here holds the slot no longer (`agent_hub.operations.dedupe`)
    refused = review_records.refusal(recorded)
    if refused is not None:
        # H3f itself refused: only then does the answer name its reason (`review_records.outcome`)
        return refused[0], refused[1], None, True
    # H3b: one live review of a kind per pull request, head and result, also against a registration close before
    # (ADR-1145)
    if not reviews.claim(
        connection,
        request.type,
        request.review_once,
        wg_id=task.wg_id,
        operation=UUID(request.operation_id),
        now=now,
        records=features.enabled(RECORDS_DECIDE),
    ):
        return "rejected", reviews.CODE, None, False
    return "accepted", None, None, False


def _child_placement(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    decision: tuple[str, str | None],
    *,
    now: datetime,
) -> tuple[str, str | None, UUID | placement.Waits | None]:
    """The decision with the device of the child of an accepted `subagent.request`, decided before the decision is
    written (module docstring, step 5): a subagent of a parent whose device does not run the task's chosen model, or
    would not start it on the model of its owner's setting for subagents, is refused (`CHILD_MODEL_REFUSAL`); one with
    no usable eligible device with room that cannot wait for one (`placement.Waits`, not `routable`, only while the
    hub switch `child_anywhere` is on: the parent's runner cannot follow a child elsewhere or no other device could
    take it) is refused `CHILD_CAPACITY_REFUSAL` (`CHILD_VERSION_REFUSAL` on a parent below the minimum runner
    version), a routable one is accepted and waits without a device; every other decision unchanged, without a
    device. A reviewer of the preferred Review 2 model takes the device `_review_fallback` found for it, one that runs
    its program, or waits for one as any child; it fell back before the checks where no device could ever start it. A
    subagent that names no model takes the program the hub chooses for it first (`_place_chosen`), except a Review 1,
    which runs the implementer's (`_review_1`) and waits for a device of it."""
    state, error_code = decision
    if state != "accepted" or request.type != SUBAGENT_REQUEST:
        return state, error_code, None
    reviewed = _reviewed(connection, request, task)
    reviewer = _own_combination(reviewed)
    # a reviewer of the second program was placed by `_review_fallback` (else it fell back there), whether it has its
    # own combination or runs its task's; one of the first program, for a task of the second, is placed here like a
    # subagent the hub chose the program for
    device: UUID | placement.Waits | None = _placed().get(request.operation_id)
    if device is None and reviewer is None and not isinstance(reviewed, implementer.OnTask):
        device = _place_chosen(connection, task, parent, request, now=now)
    if device is None:
        kept = reviewed.access if isinstance(reviewed, review_child.Kept) else None
        device = _place(connection, task, parent, request, now=now, reviewer=reviewer, kept=kept)
    if device is None or (isinstance(device, placement.Waits) and not device.routable):
        # KONZEPT E-89: a parent device below the minimum runner version gets no child; asked again once it is updated
        old = placement.below_minimum(connection, parent.device_id)
        if old:
            return "denied", CHILD_VERSION_REFUSAL, None
        if isinstance(device, placement.Waits) and device.full is not None:
            # a subagent limit of the hub's settings (ADR-088 section 2): the runners know the one code, the hub's log
            # names the setting reached
            LOG.info("subagent.limit_reached operation=%s setting=%s", request.operation_id, device.full)
            by_task = device.full == placement.TASK_LIVE
            return "denied", TASK_LIVE_REFUSAL if by_task else DEVICE_WAITING_REFUSAL, None
        # rule E-92: no full or ineligible device is named for want of one, and this parent cannot wait elsewhere
        return "denied", CHILD_MODEL_REFUSAL if device is None else CHILD_CAPACITY_REFUSAL, None
    return state, error_code, device


def _place(
    connection: Connection,
    task: TaskRow,
    parent: Parent,
    request: RegistrationRequest,
    *,
    now: datetime,
    reviewer: combinations.Combination | None,
    kept: combinations.Combination | None = None,
) -> UUID | placement.Waits | None:
    """The child's device (`children.child_device`) for the request's model, with the reviewer's own program: a reviewer
    of either program may stay beside its parent while that runner starts it (`placement.parent_starts`, ADR-1882 as
    amended on 2026-12-29). `kept`: the access of a reviewer that runs its task's program (`review_child.Kept`), which
    names the devices that open it and no program of its own."""
    access = reviewer if kept is None else kept
    return children.child_device(
        connection,
        task,
        parent,
        now,
        requested_model=_requested(connection, task, parent, request)["requested_model"],
        runtime=None if reviewer is None else reviewer.runtime_feature,
        needs=None if access is None else access.needs,
        own=reviewer is not None,
        devices=None if access is None else access.devices,
    )


def _place_chosen(
    connection: Connection, task: TaskRow, parent: Parent, request: RegistrationRequest, *, now: datetime
) -> UUID | None:
    """The device of a subagent whose program the hub chooses anew (ADR-1027 section 5,
    `agent_hub.agents.choice.for_child`): one that nobody named a model for - neither its request, the orchestrator's
    executor model, its owner's setting for subagents nor its task -, of a task whose program the hub chose as well. It
    runs the other program only while that one's access wins the same choice as for a new task - the better free
    subscription, or for a task on API keys the key with fewer live sessions - and a device that can use that access
    (`Combination.devices`) takes the child on it now;
    its combination is then this registration's decision (`_REVIEWED`), which the child is created with. None: it runs
    its task's program and is placed as any child."""
    known = settings.access()
    if known is None:
        return None
    held = pinning.effective(pinning.of_task(connection, task.id), known.features).combination
    if held is None or not held.by_hub:
        return None
    named = _open_models(connection, task, parent, request, further=held.further)
    if named is None:
        return None
    models, bound = named
    asked = choice.Asked(
        user=task.owner_id,
        org=task.org_id,
        wg=task.wg_id,
        root_key=known.root_key,
        now=now,
        admin_on=known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        models={held.program: models},
        required=held.program if bound else None,
    )
    chosen = choice.for_child(connection, asked, held)
    if chosen is None:
        return None
    device = children.child_device(
        connection,
        task,
        parent,
        now,
        runtime=chosen.runtime_feature,
        needs=chosen.needs,
        own=True,
        devices=chosen.devices,
    )
    if not isinstance(device, UUID):
        return None  # no room on a device of that program now: never a wait for it while the task's own could run it
    cast(dict[str, Reviewed], _REVIEWED.get())[request.operation_id] = chosen
    return device


def _open_models(
    connection: Connection, task: TaskRow, parent: Parent, request: RegistrationRequest, *, further: bool
) -> tuple[tuple[str | None, ...], bool] | None:
    """The models named for a subagent on its task's program, the first one first, as the access decision finds them
    (`access.DECIDED_MODEL`), and whether they are required: that of its parent's binding, which is, else the task's
    role model and its owner's default, which are preferences. In a `further` program only the role model is named
    (`access.PROGRAM_MODELS`): its sessions are bound by the task's pin and never run the owner's default.
    None: it runs that program without a choice (`_place_chosen`), because somebody named its model - one the hub gave
    the task by its role (`task.model_by_role`, ADR-1012 section 4) is nobody's choice -, or because it lives in the one
    VM of its task (a test workgroup, ADR-112), which holds the sessions of one program (ADR-3028)."""
    requested = _requested(connection, task, parent, request)["requested_model"]
    if requested is not None or children.setting_model(connection, task.owner_id, None, task.id) is not None:
        return None
    named = (
        "SELECT (t.model_id IS NOT NULL AND NOT t.model_by_role) OR COALESCE((SELECT p.vm_per_task"
        " FROM hub.wg_vm_policy p WHERE p.wg_id = t.wg_id), false), s.bound_family IS NOT NULL, s.bound_model_id,"
        " t.model_id, u.model_id FROM hub.task t JOIN hub.session s ON s.id = %s"
        " LEFT JOIN hub.user_settings u ON u.user_id = t.owner_id WHERE t.id = %s"
    )
    kept, bound, bound_model, role, default = _one(connection, named, (parent.id, task.id))
    if kept:
        return None
    if further:
        return (role,), False
    return ((bound_model,), True) if bound else ((role, default), False)


@dataclass(frozen=True)
class _Route:
    """What the routing of an accepted operation to a central executor reads (module docstring, step 4)."""

    device: UUID
    wg_id: UUID
    operation_type: str
    handover: central.Handover | None
    root_key: bytes


def _write_decision(
    connection: Connection,
    operation: UUID,
    decision: tuple[str, str | None, UUID | None],
    *,
    route: _Route,
    now: datetime,
    online_seconds: int,
) -> tuple[str, str | None, UUID | None]:
    """Step 5: the routing of an accepted operation (step 4) - a hand-over the hub cannot route is `rejected` with
    `params_lost`, and the review row it claimed (H3b) is released -, the decision in the operation row and transition
    2; the state and error code written and the central executor the operation was routed to, None when the session's
    device executes it."""
    state, error_code, duplicate_of = decision
    executor = None
    if state == "accepted":
        try:
            executor = central.route_operation(
                connection,
                device=route.device,
                wg_id=route.wg_id,
                operation_type=route.operation_type,
                handover=route.handover,
                root_key=route.root_key,
                now=now,
                online_seconds=online_seconds,
            )
        except central.HandoverLost:
            state, error_code = "rejected", central.LOST
            # the review row H3b claimed for it stops holding (kept, E-66), so the same review can be asked again
            reviews.release(connection, operation, now)
    connection.execute(
        "UPDATE hub.operation SET state = %s, error_code = %s, duplicate_of = %s, decided_at = %s, executor_id = %s"
        " WHERE id = %s",
        (state, error_code, duplicate_of, now, executor, operation),
    )
    add_transition(connection, operation, state, error_code, at=now, by_id=None)
    return state, error_code, executor


def _mac_decision(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    device: UUID,
    *,
    decision: tuple[str, str | None],
    switches: Switches,
    now: datetime,
) -> tuple[str, str | None, mac_store.Session | None, str | None]:
    """Step 5c (ADR-1106, `agent_hub.macbooking.registration`): the decision, refused `workvm_unavailable` for a
    `mac.request` whose workgroup's booked box is in another device's stock or whose booking is pending on the request
    that created it (`registration.refusal`), with the session whose registration decides a booking
    (`registration.applies`), None for every other registration and every refused one, and the reason of such a
    refusal (`elsewhere` or `pending`, else None), which the answer names (`registration.refused_field`)."""
    state, error_code = decision
    if state != "accepted" or not mac_registration.applies(connection, request.type, device, switches):
        return state, error_code, None, None
    session = mac_store.Session(
        id=UUID(request.session_id), task_id=task.id, wg_id=task.wg_id, org_id=task.org_id, device_id=device
    )
    refused = mac_registration.refusal(connection, session, request.type, now)
    if refused is None:
        return state, error_code, session, None
    return "rejected", mac_registration.CODES[refused], None, refused


@dataclass(frozen=True)
class _Accepted:
    """What the work of an accepted operation reads (`_answer_work`)."""

    accepted: bool
    parent: Parent
    person: UUID | None
    booking: mac_store.Session | None
    operation: UUID
    dispatched: dispatch.Decision | None = None
    """The decision of H4c, computed once by `register` (ADR-1191)."""
    readied: readying.Decision | None = None
    """The decision of H3e (Ready), computed once by `register` (ADR-1191)."""
    recorded: review_records.Decision | None = None
    """The decision of H3f (a review record), computed once by `register` (ADR-1191)."""
    entry: repairs.Entry | None = None
    """The entry of a `task.capture`, read once by `register` (ADR-2778)."""
    todo: dict[str, Any] | None = None
    """The answer of the to-do work `register` did before the operation's audit row (`_todo_work`)."""
    chosen: tuple[combinations.Combination | None, str | None] = (None, None)
    """What a task the operation captures runs, read by `register` before the audit lock (`requests.combination`)."""


def _answer_work(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    task: TaskRow,
    decided: _Accepted,
    *,
    now: datetime,
    switches: Switches,
    origin: str | None = None,
) -> None:
    """The work an accepted operation does in its registration: a `task.capture`
    assigns its entry, a `pull.note` stores its note (ADR-2925), a `milestone.*` answers its work, a `mac.request` or
    `mac.release` whose registration decides a booking (step 5c, ADR-1106) answers its order (`mac_booking`), and a pull
    request write that named its repository answers the page address (`pull_page`, PR-2279, with `origin` the hub's
    public address)."""
    _answer_capture(
        connection,
        outcome,
        request,
        task,
        decided.entry,
        accepted=decided.accepted,
        parent=decided.parent,
        now=now,
        switches=switches,
        chosen=decided.chosen,
    )
    _answer_milestone(
        connection,
        outcome,
        request,
        task,
        accepted=decided.accepted,
        parent=decided.parent,
        person=decided.person,
        now=now,
    )
    if decided.accepted:
        _answer_todo(connection, outcome, request, task, decided.todo, switches=switches)
        _answer_note(connection, outcome, request, task, parent=decided.parent, now=now, switches=switches)
        if request.ci_rerun is not None:
            # ADR-889: the start of the named checks is stored, or refused with its reason
            outcome.body[ci_operations.ANSWER] = ci_operations.order(
                connection, task, request.ci_rerun, operation=decided.operation, session=decided.parent.id, now=now
            )
        if request.rules_release is not None:
            # ADR-4767: the release of the person whose hosted orchestrator asks, or why it was refused
            released, stored = rulesops.order(
                connection, _asker(task), request.rules_release, session=decided.parent.id, now=now
            )
            outcome.body[rulesops.ANSWER] = released
            if stored is not None:
                outcome.effects.signal(rulesops.RELEASED, **stored)
    if decided.accepted:
        # ADR-1259 section 3: the tag of the task's pull request the hub matched, which the device carries out
        outcome.body.update(dispatch.answer(decided.dispatched))
        outcome.body.update(_merge_answer(connection, request, task, now=now, ended=outcome.ended_merges))
        # H3e (WP-29b): the hub's own writer marks the draft ready (`agent_hub.prflow.ready`); the device writes nothing
        if readying.record(connection, decided.readied, decided.operation, now):
            outcome.body.update(readying.answer(request.type, request.ready_target))
            if decided.readied is not None and decided.readied.outside is not None:
                outside_hold.tell(connection, outcome.effects)  # a new Ready ends the hold of a refused one
            else:
                readying.tell(decided.readied, outcome.effects)  # its facts and its write begin after the commit
        # H3f: the review record and its findings (nothing compares it with a review comment) and, with
        # `records_decide`, its review row and columns (the answer's field is `review_records.field` of the outcome)
        review_records.record(connection, decided.recorded, switches=switches, now=now, effects=outcome.effects)
        # PR-2279: the page address the device puts first in the text (`agent_hub.operations.pullpage`)
        outcome.body.update(
            pullpage.answer(
                connection, request.type, request.pull_page, org=task.org_id, switches=switches, origin=origin
            )
        )
    if decided.accepted and decided.booking is not None:
        ordered = mac_registration.order(
            connection, request.type, decided.booking, operation=decided.operation, facts=request.mac_booking, now=now
        )
        if ordered is not None:
            outcome.body["mac_booking"] = ordered


def _ready_decision(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    features: frozenset[str],
    running: int | None,
    *,
    switches: Switches = OFF,
    now: datetime | None = None,
) -> readying.Decision | None:
    """H3e (WP-29b of ADR-1932, ADR-1191): Ready decided once from the hub's own facts, reused for the refusal and the
    answer; only for a registration that passed the local checks (a local rejection names no target). Whether the
    device announced `ready.hub` and its runner version (`running`, which refuses a runner below
    `policy.GATE_WORK_MINIMUM`, `readying.refuses_below_gate_work`) come from the one read of the device of the
    registration (`features`, `features_and_version`, ADR-1191 section 6), no statement of their own; `switches` and
    `now` decide a pull request outside the core repositories (`readying.outside_decision`)."""
    if request.local_check != "passed":
        return None
    return readying.decide(
        connection,
        request.type,
        request.ready_target,
        org=task.org_id,
        wg_id=task.wg_id,
        task_id=task.id,
        announced=lambda: readying.FEATURE in features,
        version=lambda: running,
        switches=switches,
        now=now,
    )


MERGE_ANSWER = "merge_request"
"""The field of the hub's answer to an accepted `github.merge` (H3d, ADR-1905)."""


def _merge_target(request: RegistrationRequest) -> merge_requests.Target | None:
    """The `merge_target` of a `github.merge` in the form `merge_requests.for_task` takes; None for every other type."""
    found = request.merge_target
    if request.type != releases.MERGE_TYPE or found is None:
        return None
    return merge_requests.Target(found.repo, found.number, found.head_sha, found.pull.epoch, found.pull.tag)


def _merge_answer(
    connection: Connection, request: RegistrationRequest, task: TaskRow, *, now: datetime, ended: list[UUID]
) -> dict[str, Any]:
    """H3d (module docstring, ADR-1905): an accepted `github.merge` asks the hub's merge request of the task owner - the
    person the session acts for (`_asker`, KONZEPT E-72) - for exactly its `merge_target` of the session's own task,
    with the operation's ID as the request's idempotency key, pins the answer with the operation
    (`merge_requests.for_task`) and answers it as `merge_request`: the request, or its refusal `{error, reason?}`.
    Empty for every other type. The device executes nothing of it: its executor returns this answer
    (`agent_runner.github.merge_answer`). `ended`: `Outcome.ended_merges`."""
    target = _merge_target(request)
    if target is None:
        return {}
    operation = UUID(request.operation_id)
    answer = merge_requests.for_task(
        connection, _asker(task), task.wg_id, task.id, target, operation=operation, now=now, ended=ended
    )
    return {MERGE_ANSWER: answer}


def _merge_replayed(connection: Connection, request: RegistrationRequest, session: _Session) -> dict[str, Any]:
    """The answer an accepted `github.merge` pinned (`merge_requests.pinned`), for a repetition of its registration:
    never asked again, also after a grant arrived meanwhile; a repetition that names another target is
    `409 id_conflict`. Empty for every other type (no read, no lock)."""
    if request.type != releases.MERGE_TYPE:
        return {}
    target = _merge_target(request)
    if target is None:
        raise HubError("id_conflict")  # an accepted `github.merge` named its target (H3d): this names none
    found = merge_requests.pinned(connection, UUID(request.operation_id), session.task_id, target)
    return {} if found is None else {MERGE_ANSWER: found}


def _announce_executor(outcome: Outcome, executor: UUID | None) -> None:
    """A routed operation's answer names its executor, which gets the hint `reconcile` after the commit."""
    if executor is not None:
        outcome.body["executor_id"] = str(executor)
        outcome.effects.hint(executor, "reconcile", {})


def _answer_decision(
    connection: Connection,
    outcome: Outcome,
    request: RegistrationRequest,
    decision: tuple[str, str | None, UUID | None],
    *,
    child: UUID | None,
    announced_now: frozenset[str],
    device: UUID,
    operation: UUID,
    task: TaskRow,
    now: datetime,
    executor: UUID | None,
    refused: tuple[dispatch.Decision | None, readying.Decision | None, _Recorded],
    ended: bool,
) -> None:
    """The answer of the decision written (`register`, after the child): the body of the decision with the fields the
    parent's device announced (`announced_now`), the fields later work packages register (ADR-820), the executor of a
    routed operation, the reasons of a refusal of H4c, H3e and H3f (`refused`: `dispatched`, `readied` and what the
    record's check decided, its field and outcome as `_refused_fields` takes them) and the end of a review comment of
    H3b (`ended`), in this order and in the caller's transaction."""
    state, error_code, duplicate_of = decision
    dispatched, readied, record_outcome = refused
    knows = compat.KNOWS_CODE in announced_now
    outcome.body = _answer(
        connection,
        state,
        error_code,
        duplicate_of,
        child,
        with_profile=_with_profile(connection, request),
        with_access=MODEL_ACCESS_ORDER in announced_now,
        lookups=ORCHESTRATOR_LOOKUPS in announced_now,
        tools=PROFILE_TOOLS in announced_now,
        with_cpus=VM_CPUS in announced_now,
        with_program=CHILD_PROGRAM in announced_now,
        knows_outdated=knows,
        request=request,
    )
    outcome.body.update(compat.refusal_field(error_code, request, knows=knows))
    # ADR-820 (WP-00): the fields later work packages register for the answer (`<area>/operation_decisions.py:FIELDS`)
    decisions.operation_fields(
        decisions.OperationDecisionRequest(
            connection=connection,
            device_id=device,
            operation_id=operation,
            operation_type=request.type,
            state=state,
            task_id=task.id,
            now=now,
        ),
        outcome.body,
    )
    _announce_executor(outcome, executor)
    refusal = (state, error_code)
    outcome.body.update(_refused_fields(refusal, dispatched, readied, record_outcome, details=_reads_details(request)))
    # H3b: the end of a review comment, only to a device whose parser takes the flag (`reviews.ended_field`)
    outcome.body.update(reviews.ended_field(ended, announced=REVIEW_ENDED in announced_now))


def _audit_decision(
    connection: Connection,
    request: RegistrationRequest,
    task: TaskRow,
    parent: Parent,
    decided: tuple[str, str | None, UUID | None],
    *,
    now: datetime,
    record: _Recorded = _Recorded(),  # noqa: B008 - an immutable tuple
    review_ended: bool = False,
    switches: Switches = OFF,
) -> tuple[UUID | None, dict[str, Any] | None]:
    """`register`, under the audit lock and the task's row, in this order: the person the audit names and a child is
    started for (an active member of the org, else nobody, ADR-636); the work of an accepted to-do registration
    (`_todo_work`), before its audit row, which keeps whether it was refused; the audit row `operation.<state>` of the
    decision `decided` (state, error code, duplicate), with the digest of an accepted to-do registration's clear field,
    which a repetition must carry unchanged, what the check of the registration's record decided (`record`: its field
    and `review_records.outcome`, H3f, H3g or H3h) and whether check H3b ended a review comment (`review_ended`,
    `reviews.ended`), so a repetition answers the same. The person and the to-do work's answer (None without one)."""
    state, error_code, duplicate_of = decided
    ref = OperationRef(
        id=UUID(request.operation_id),
        org_id=task.org_id,
        wg_id=task.wg_id,
        task_id=task.id,
        session_id=parent.id,
        device_id=parent.device_id,
        type=request.type,
        github_identity=None if request.github_identity is None else UUID(request.github_identity),
        triggered_by=None if request.triggered_by is None else UUID(request.triggered_by),
    )
    person = on_behalf_of(connection, task.org_id, ref.triggered_by)
    worked = None
    if state == "accepted":
        worked = _todo_work(connection, request, task, parent=parent, person=person, now=now, switches=switches)
    digest = todo_ops.fingerprint(request.type, request.task_todo) if state == "accepted" else None
    if not carries(
        state,
        record=record.outcome,
        record_notes=record.notes,
        task_todo=digest,
        task_todo_refused=todo_ops.refused(worked),
        review_ended=review_ended,
    ):
        deferred()  # its one audit row is the row of its end, which names the acceptance (`operations.steps`)
        return person, worked
    audit_step(
        connection,
        ref,
        state,
        now,
        actor_kind=agent_kind(parent.depth),
        actor_id=parent.id,
        error_code=error_code,
        duplicate_of=duplicate_of,
        local_check=request.local_check,
        on_behalf_of=person,
        # every kind keeps its outcome under the field of its record (`review_records.Decision.field`)
        record=None if record.outcome is None else (record.field, record.outcome),
        record_notes=record.notes,
        task_todo=digest,
        task_todo_refused=todo_ops.refused(worked),
        review_ended=review_ended,
    )
    return person, worked


def _new_task(request: RegistrationRequest) -> requests.PersonRequest | requests.NewTask | None:
    """The task the registration may capture, whose sealed `task.meta` it stores; None for every other one."""
    if request.type == PERSON_REQUEST:
        return request.person_request
    if request.type == TASK_CAPTURE and request.task_capture is not None:
        return request.task_capture.new
    return None


def _captures(
    connection: Connection,
    request: RegistrationRequest,
    session: _Session,
    *,
    root_key: bytes,
    switches: Switches,
    now: datetime,
) -> tuple[list[Any], dict[str, str], tuple[combinations.Combination | None, str | None] | HubError]:
    """The events the registration stores, the task it may capture with its workgroup, and what that task runs
    (`requests.combination`), read here before the audit lock, so that no other registration waits for it (ADR-1191).
    A refusal of that combination is answered, not raised: the repetition of a registration the hub holds already
    captures nothing anew and gets its first answer, whatever the workgroup's default says since. A `person.request`
    captures no task (H4a refuses it), so nothing is chosen for it."""
    asked = _new_task(request)
    if asked is None or request.local_check != "passed":
        return [request.params_event], {}, (None, None)
    requests.check_meta(asked, session.wg_id)
    chosen: tuple[combinations.Combination | None, str | None] | HubError = (None, None)
    try:
        if request.type == TASK_CAPTURE:
            chosen = requests.combination(connection, session.task_id, root_key=root_key, switches=switches, now=now)
    except HubError as refused:
        chosen = refused
    return [request.params_event, asked.meta_event], {asked.task_id: str(session.wg_id)}, chosen


def _store_params(
    connection: Connection,
    request: RegistrationRequest,
    events: list[Any],
    device: UUID,
    *,
    now: datetime,
    root_key: bytes,
    created: dict[str, str],
) -> tuple[str, Callable[[], object]]:
    """Step 2: the checks of the registration's events, the audit lock and the check of the params event's header; the
    ID of the params event and the call that stores it. The registration makes that call last: every append of the
    workgroup waits for the scope head it takes, and nothing the registration runs reads the event. The registration of
    a captured task stores its events at once, since the task's `task.meta` is read again in the same transaction; its
    audit row takes the audit lock before the head there as well (`agent_hub.events.store`)."""
    event = request.params_event
    header = event.get("header")
    if created or not isinstance(header, dict) or header.get("kind") != PARAMS_KIND:
        stored = append_events(
            connection, events, str(device), now=now, root_key=root_key, created_tasks=created, audits=True
        )[0]
        # held already when an event was stored now; a repetition stores none and holds no scope head either
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        _check_header(request, stored.event["header"])
        return stored.id, lambda: None
    # the organization's row, no scope head
    ready = check_events(connection, events, str(device), now=now, root_key=root_key, origin_seqs=None)
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    ready = recheck_events(connection, ready)  # a repetition that waited for the first registration finds its event
    _check_header(request, header)

    def store_last() -> object:
        return send_events(connection, ready, now=now)()

    return str(header["id"]), store_last


def _held_tasks(
    connection: Connection, request: RegistrationRequest, session: _Session, *, switches: Switches
) -> tuple[TaskRow, UUID | None]:
    """The session's task held for the registration, and with it, in one statement in the order of their IDs, the task
    responsible for a reviewed pull request whose findings open to-dos there (H3f, ADR-2294 point 6;
    `review_records.responsible`, `review.held_tasks`), with that task's ID (None when none is held beside it)."""
    responsible = review_records.responsible(
        connection, request.type, request.review_record, switches=switches, org=session.org_id
    )
    own = UUID(str(session.task_id))
    tasks = lock_tasks(connection, review.held_tasks(own, responsible))
    return cast(TaskRow, tasks.get(own)), responsible


def register(
    connection: Connection,
    device: UUID,
    request: RegistrationRequest,
    *,
    now: datetime,
    root_key: bytes,
    subagent_limits: SubagentLimits = DEFAULT_SUBAGENT_LIMITS,
    online_seconds: int = DEFAULT_DEVICE_ONLINE_SECONDS,
    switches: Switches = OFF,
    origin: str | None = None,
) -> Outcome:
    """Register and decide one operation in the caller's transaction (module docstring); `online_seconds` is the
    presence window of a central executor (routing, step 4); a moving task refuses a registration and a child may
    start on another device (ADR-631, `agent_hub.operations.children`). `switches` are the hub's features: the types
    of a feature that is off are unknown (H3), and with `work_management` on, the task an accepted
    `task.capture` captures gets its watchers
    (`agent_hub.tasks.requests.create`). `origin` is the hub's public address, the host of the page address an accepted
    pull request write answers (`pullpage.answer`, PR-2279; None answers none).

    The statements of a `subagent.request` go out in pipeline mode, as those of `tasks.completion.report`: a write or
    a lock whose answer the registration does not read costs no wait of its own (ADR-1191: it runs about a hundred
    statements). Only this type: the work of others reads `rowcount` right after a write (`readying.record`, the Mac
    booking), which a pipeline knows only once the answer is fetched. In the same block the rows several of its checks
    ask for are read once (`_one_read`)."""
    with _one_read(connection) if request.type == SUBAGENT_REQUEST else nullcontext():
        return _register(
            connection,
            device,
            request,
            now=now,
            root_key=root_key,
            subagent_limits=subagent_limits,
            online_seconds=online_seconds,
            switches=switches,
            origin=origin,
        )


@contextmanager
def _one_read(connection: Connection) -> Iterator[None]:
    """The registration of a `subagent.request`: its statements in pipeline mode, and the rows it does not write read
    once (V33 of the hub call inventory) - the parent's device (`agent_hub.device.row`, kept by `_held_state` once it
    is read) and what `agent_hub.db.kept.once_registered` keeps: the task's pin and model, the profiles and the
    scheduler's inputs. Its transaction keeps one plan per statement: the reads whose planning weighs were prepared
    before the connection was lent (`agent_hub.operations.rehearsal`)."""
    with connection.pipeline(), kept_reads.registration(connection), device_row.kept(None):
        connection.execute(rehearsal.KEEP_PLANS)
        yield


def _held_state(connection: Connection, request: RegistrationRequest, task: TaskRow, device: UUID) -> str:
    """The state of the registering session, read under AUDIT_LOCK and the task lock, once the task is not moving
    (ADR-631: the mark is read again under these locks, so no operation slips past a release request); for a
    `subagent.request` the row of the parent's device is read with it and kept for every check of that device
    (`_one_read`). The reads go out before the first answer is read: one wait in the pipeline."""
    state_sent = connection.execute("SELECT state FROM hub.session WHERE id = %s", (request.session_id,))
    device_sent = device_row.sent(connection, device) if request.type == SUBAGENT_REQUEST else None
    marks.refuse_operation(connection, task.id)
    state = cast(tuple[str], state_sent.fetchone())[0]
    if device_sent is not None:
        device_row.keep(device_sent())
    return state


def _requested_at(request: RegistrationRequest, now: datetime) -> datetime:
    """Step 1: the time the device asked, at most `FUTURE_SKEW` ahead of the hub clock."""
    requested_at = moment(request.requested_at)
    if requested_at > now + FUTURE_SKEW:
        raise _invalid("/requested_at")
    return requested_at


def _register(
    connection: Connection,
    device: UUID,
    request: RegistrationRequest,
    *,
    now: datetime,
    root_key: bytes,
    subagent_limits: SubagentLimits,
    online_seconds: int,
    switches: Switches,
    origin: str | None,
) -> Outcome:
    """`register`, in the pipeline it opened for the type."""
    request.check_form()
    _fresh_review()  # this registration's review-child decision and its reviewer's device, each decided once
    requested_at = _requested_at(request, now)
    session = _session(connection, UUID(request.session_id), device)
    rulesops.hold(connection, request.type, UUID(request.session_id))  # ADR-4767: before the audit lock
    events, created, chosen = _captures(connection, request, session, root_key=root_key, switches=switches, now=now)
    params_event_id, store_params = _store_params(
        connection, request, events, device, now=now, root_key=root_key, created=created
    )
    _check_session(request, session)
    if request.type == SUBAGENT_REQUEST and request.github_identity is not None:
        # without a lock: the events above hold the organization's row against an append to its log, and a write of its
        # credentials holds that row while it waits for the audit lock this registration has
        identities.require_feature(connection, session.org_id, root_key, share=False)
    operation = UUID(request.operation_id)
    inserted = connection.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " dedupe_epoch, dedupe_tag, params_event_id, created_at, github_identity, triggered_by, boot_key, boot_sig,"
        " mirror_target) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, 'received', %s, %s, %s, %s,"
        " %s, %s, %s, %s, %s"
        " FROM hub.session WHERE id = %s ON CONFLICT (id) DO NOTHING RETURNING id",
        (
            operation,
            request.type,
            None if request.dedupe is None else request.dedupe.epoch,
            None if request.dedupe is None else request.dedupe.tag,
            params_event_id,
            requested_at,
            request.github_identity,
            request.triggered_by,
            *request.boot(),
            None if request.mirror_target is None else bytes.fromhex(request.mirror_target),
            request.session_id,
        ),
    ).fetchone()
    if inserted is None:
        replayed = _replay(connection, request, params_event_id, session, now, switches=switches, origin=origin)
        store_params()
        return replayed
    if isinstance(chosen, HubError):
        raise chosen  # a new registration only: nothing of it is kept
    add_transition(connection, operation, "received", None, at=requested_at, by_id=device)
    task, responsible = _held_tasks(connection, request, session, switches=switches)
    session_state = _held_state(connection, request, task, device)
    parent = Parent(id=UUID(request.session_id), device_id=device, vm_id=session.vm_id, depth=session.depth)
    # H4c (ADR-1259, ADR-1191): one lookup per registration, reused for the refusal and the answer
    dispatched = dispatch.decide(
        connection, request.type, request.dispatch_pull, wg_id=task.wg_id, task_id=task.id, switches=switches
    )
    rerun_refused = rerun.decide(connection, request.type, request.rerun_target, org=task.org_id)
    # ADR-2778: one read of the entry, reused for the refusal and the assignment - its target may close in between
    entry = repairs.read(connection, request.task_capture, task)
    # one statement for every feature flag and the runner version (H3e and the answer)
    # ADR-1882 amendment of 2026-12-23: a reviewer whose preferred model cannot be used for the task runs the base's
    # `review2_model`; every check below judges the request on that model
    announced_now, request, readied, recorded = _device_facts(
        connection, request, task, parent, now=now, switches=switches, responsible=responsible
    )
    state, error_code, held, by_record = _decide(
        connection,
        request,
        task,
        session_state=session_state,
        parent=parent,
        now=now,
        subagent_limits=subagent_limits,
        features=switches,
        dispatched=dispatched,
        rerun_refused=rerun_refused,
        readied=readied,
        recorded=recorded,
        entry=entry,
    )
    # H3b names its end of a review comment by a marker (`reviews.ENDED`): written as `params_invalid`, flag beside it
    ended = error_code == reviews.ENDED
    error_code = reviews.ENDED_CODE if ended else error_code
    duplicate_of = None if held is None else held.operation_id
    state, error_code, booking, mac_refused = _mac_decision(
        connection, request, task, device, decision=(state, error_code), switches=switches, now=now
    )
    state, error_code, device_of_child = _child_placement(
        connection, request, task, parent, (state, error_code), now=now
    )
    state, error_code, executor = _write_decision(
        connection,
        operation,
        (state, error_code, duplicate_of),
        route=_Route(
            device=device,
            wg_id=session.wg_id,
            operation_type=request.type,
            handover=request.handed_over(),
            root_key=root_key,
        ),
        now=now,
        online_seconds=online_seconds,
    )
    # H3f, H3g, H3h: what the record's check decided for the decision written, under the record's field, kept with the
    # audit row so a repetition answers the same
    record_outcome = _Recorded.of(recorded, state=state, refused=by_record)
    ended = ended and (state, error_code) == ("rejected", reviews.ENDED_CODE)
    # the person the audit names, the work of an accepted to-do registration, then the decision's audit row
    person, worked = _audit_decision(
        connection,
        request,
        task,
        parent,
        (state, error_code, duplicate_of),
        now=now,
        record=record_outcome,
        review_ended=ended,
        switches=switches,
    )
    outcome = Outcome({})
    child = (
        children.create_child(
            connection,
            task,
            parent,
            operation,
            now,
            effects=outcome.effects,
            github_identity=request.github_identity,
            triggered_by=person,
            agent_profile=None
            if request.child_profile is None
            else profiles.for_task(  # H2b resolved the name before it accepted
                connection,
                task.id,
                cast(
                    profile_model.Profile, profiles.resolve(connection, task.org_id, task.wg_id, request.child_profile)
                ),
            ),
            **_requested(connection, task, parent, request),
            device=device_of_child,
            # ADR-1882: a review child of the accepted second program gets its own combination before its access, as
            # does a subagent the hub chose the other program for (`_place_chosen`)
            combination=_review_child(connection, request, task),
            early_compaction=compaction.ordered(request.child_compaction),
        )
        # only for the decision written: a hand-over the hub could not route was accepted when the child's device was
        # chosen and is written `rejected` with `params_lost` (step 5), and then no child exists
        if device_of_child is not None and state == "accepted"
        else None
    )
    _keep_fallback(connection, request, task, child, now=now, operation=operation)
    _answer_decision(
        connection,
        outcome,
        request,
        (state, error_code, duplicate_of),
        child=child,
        announced_now=announced_now,
        device=device,
        operation=operation,
        task=task,
        now=now,
        executor=executor,
        refused=(dispatched, readied, record_outcome),
        ended=ended,
    )
    outcome.body.update(rerun.answered(rerun_refused, (state, error_code), features=announced_now))
    # step 5c: which of the two refusals of the code `workvm_unavailable`, only to a device whose parser takes the field
    outcome.body.update(
        mac_registration.refused_field(mac_refused, (state, error_code), announced=MAC_REFUSAL in announced_now)
    )
    # H4b: the refused parameter's reason and what is allowed, in the same way
    outcome.body.update(
        child_refusal.field(_CHILD_REFUSED.get(), (state, error_code), announced=CHILD_REFUSAL in announced_now)
    )
    _answer_work(
        connection,
        outcome,
        request,
        task,
        _Accepted(
            accepted=state == "accepted",
            parent=parent,
            person=person,
            booking=booking,
            operation=operation,
            dispatched=dispatched,
            readied=readied,
            recorded=recorded,
            entry=entry,
            todo=worked,
            chosen=chosen,
        ),
        now=now,
        switches=switches,
        origin=origin,
    )
    outcome.effects.org_frame(task.org_id, "operation", operation_row(connection, operation))
    if child is None:
        # with a child its creation refreshed the task's attention after the decision was written (`refresh_task`)
        # ADR-4581: an accepted operation of a session that rests makes its task `working` until the operation ends
        settle(connection, task.id, now, Actor("device", parent.device_id), outcome.effects)
    store_params()  # the workgroup's scope head last: held for this statement and the commit alone
    return outcome
