"""Registration of an operation at the hub (03-api.md section 8.3, `POST /v1/device/operations`; 05-runner.md section 12
steps 4-5; 04-crypto.md sections 4.10 and 5.12; ADR-012).

`build(...)` writes the registration body once, before the first attempt:

- the encrypted `operation.params` event `{operation_id, type, params, idempotency_key?}` (workgroup scope, the
  session's task and session in the header, `ref` = operation ID), sealed with the **current** workgroup epoch and the
  device key (`sync.seal`). `params` is their stored form (`contentfree.params`: no file contents, owner decision of
  2026-12-12); the whole parameters stay on this device. Parameters that would make the event exceed the size limit
  (E8) when written whole are left out (`params: {}`) and the operation is rejected locally with `size_exceeded`;
- `local_check` `passed` with the dedupe slot of `dedupe.dedupe_slot` (keyed with the same epoch), or `rejected`
  with the local `error_code` and no slot. An idempotency key the task already used for other content of the same
  type within the type's window (`records.key_conflict`) is rejected with `params_invalid` (`key_conflict`, KOR-28):
  the key marks the same request, it never opens a second slot;
- the plaintext `type` when it is a well-formed operation type (`contracts/common.json#/$defs/operation_type`), else
  `invalid.type` (a guest-rejected request may name anything; the params event keeps the exact type);
- `requested_at` of the journal record when it is a contract time, else the device time;
- `triggered_by` (KOR-47, ADR-078 sections 2 and 6): the acting user stamped at the receipt (`operation.actor_id`,
  `credentials.acting`, HOT-14), for the audit only (KONZEPT E-72, ADR-636); left out without one, and left out for
  a `subagent.request` or `subagent.instruct` of a typed turn (`CHILD_TYPES`): the hub hands that person to a child
  on another device (ADR-631 section 7, `subagents.remote`), and a typed turn's writer is a guess that is never passed
  on to a child (ADR-636 point 5, as `subagents.turns.passed_on` for a child on this device);
- `github_identity`: for `github.*` types the identity the pre-check resolved, for `subagent.request` the child
  session's identity of its parameter (`attribution`); left out without one;
- `child_profile` (KOR-51, ADR-094 section 3): for `subagent.request` the profile its parameter `profile` names, as
  `profiles.check` checked it; left out without one. The hub's answer then carries the child's effective profile
  (`child_profile`, `Decision.child_profile`);
- `child_model` (ADR-818 section 5): for `subagent.request` the `model_id` the request asked for, only towards a hub
  that decides the model access (`model.orders.obeys`): the hub decides the child's access for that model and answers
  the order as `child_access` (`Decision.child_access`), because the child starts before a device state lists it;
- `person_request` (ADR-351): for a `person.request` that passed the local checks, the task the hub captures for the
  person when it accepts (`person_request`): a new task ID, the person, the urgency and the task's `task.meta`
  sealed by this device. The hub's answer names the task (`request_task_id`, `Decision.request_task_id`);
- `task_capture` (ADR-2778): for a `task.capture` that passed the local checks, the ignored entry - repository, list and
  name - in plaintext, and who repairs it (`task_capture`): the task or pull request the request names, else a new task
  ID and the task's `task.meta` sealed by this device. The hub's answer names the entry's target (`capture`,
  `Decision.capture`), another one with `existing` when one was open already;
- `ci_rerun` (ADR-889): for a `ci.rerun` that passed the local checks, the pull request, its head and the names of the
  checks that run again (`ci_rerun.fields`), from which the hub stores the start (`Decision.ci_start`).
- `rules_release` (ADR-4767): for a `github.release_rules` that passed the local checks, the pull request and the head
  the person released (`rules_release.fields`), which the hub stores (`Decision.rules_release`).
- `pull_note` (ADR-2925): for a `pull.note` or `pull.note_list` that passed the local checks, the pull request, the
  note's class and head or the page's cursor in plaintext (`pull_note.fields`); the note's text stays sealed. The hub's
  answer is the stored note or the page of notes (`note`, `Decision.note`), which the pipeline keeps with the checks;
- `label_ci` (ADR-983): for a type that sets labels (`github.label_ci.LABEL_TYPES`) that passed the local checks, the
  facts its pre-check read - whether the labels it leaves contain `ci`, whether the target carries `ci` now and
  whether a defect-free Review 1 names the pull request's current head -, and for a `web.request` whether it would put
  `ci` on an issue or pull request (`label_ci.web_facts`), in plaintext, only towards a hub with
  `limits.api` 2 or more (`label_facts`, `label_ci.hub_takes_facts`): the hub never sees the parameters and refuses on
  these facts (`label_forbidden`), and it refuses such a type without them;
- `review_once` (ADR-1145): for a type that can write a review comment (`github.review_once.HUB_TYPES`) that passed
  the local checks, the facts its pre-check read - whether the comment is a review, its kind, the pull request's head,
  its number of defects, for a Review 2 its blocks_merge (and, towards a hub with `limits.api` 7, its model,
  `review_models`, `review_once.hub_takes_models`), and the reviews of the same kind the pull request's author
  already posted for that head -
  with the pull request as its link tag (`review_field`),
  and for a `web.request` whether its body carries the review marker (`review_once.web_facts`), in plaintext, only
  towards a hub with `limits.api` 3 or more (`review_facts`, `review_once.hub_takes_facts`): the hub refuses on these
  facts (`review_duplicate`), and it refuses such a type without them;
- `merge_release` (ADR-695 addendum of 2026-12-14): for a `github.merge` that passed the local checks, whether its base
  or head is a release branch, measured from the branches its pre-check read (`github.merge_release.BRANCHES`) against
  the names the hub sends (`release_names`, `github.merge_release.release_facts`), in plaintext, only towards a hub
  that sends them (`limits.api` 5): the hub refuses on these facts (`merge_release_base`) and refuses a merge without
  them.
- `merge_target` (ADR-1905): for a `github.merge` that passed the local checks, its repository, number and head
  (`github.merge_release.target_of`) and the pull request's link tag (`target_field`), in plaintext, only towards a
  hub with `limits.api` 8 or more (`merge_targets`, `merge_release.hub_takes_target`): the hub asks its own merge
  request of the person the session acts for and answers it (`merge_request`, `Decision.merge_request`), which the
  pipeline keeps with the checks for the executor; it refuses a merge without them.
- `mac_booking` (ADR-1106): for a `mac.request` that passed the local checks, its duration in plaintext
  (`{duration_minutes}`), only towards a hub that decides bookings (`mac_facts`, `hub_books_macs`: its desired state
  carries `mac_bookings`). The hub's answer then names the booking order (`mac_booking`, `Decision.mac_booking`) of a
  `mac.request` or `mac.release`, which the pipeline keeps with the checks (`MAC_BOOKING`) for the executor.
- `dispatch_pull` (ADR-1259 section 3, rule E-76): for a `github.workflow_dispatch` that passed the local checks, the
  workgroup's current epoch, the link tags of the open pull requests of its branch and the fact `workflow` (whether
  the file on the head is one the default branch held as its own state, ADR-1259 amendment of 2026-12-21: `same`,
  `changed`, `new`) and, for a light check of the CI gate, the fact
  `light` (ADR-1478) that its pre-check read
  (`github.dispatch_facts.registration`), only towards a hub with `limits.api` 4 or more (`dispatch_facts`,
  `dispatch_facts.hub_takes_facts`). The hub decides from its own links of the task whether the branch belongs to one
  of them and whether the workflow may run, and answers the tag it matched (`dispatch_pull`, `Decision.dispatch_pull`),
  which the pipeline keeps with the checks for the executor, or the reason of its refusal (`Decision.dispatch_refused`).
- `rerun_target` (ADR-3800, rule E-76): for a `github.rerun` that passed the local checks, the facts of the run its
  pre-check read (`github.rerun_facts.field`), only towards a hub with `limits.api` 20 or more (`rerun_targets`,
  `rerun_facts.hub_takes`). The hub decides whether a session may re-run it and answers the reason of its refusal
  (`Decision.rerun_refused`); an accepted answer names nothing of it.
- `review_pull` (ADR-4487): for a `subagent.request` that passed the local checks and names the parameter
  `pull_request`, the opaque tags of that pull request (`review_pull.field`), only towards a hub with `limits.api` 23 or
  more (`review_pulls`, `review_pull.hub_takes`). The hub chooses the agent program of a Review 1 by it; the answer
  names nothing of it.
- `ready_target` (WP-29b of ADR-1932): for a `github.update_pull_request` that passed the local checks, whether it
  takes a draft out of draft and, if so, the repository, the number, the head its pre-check read and the link tag
  (`github.ready_target.registration`), only towards a hub with `limits.api` 9 or more (`ready_targets`,
  `ready_target.hub_takes`). The hub decides Ready from its own facts and writes it itself; it answers
  `{accepted: true}` (`Decision.ready_target`, kept with the checks: the executor writes nothing) or the reason of its
  refusal (`Decision.ready_refused`).
- `review_record` (pull request records): for a `review.verdict` that passed the local checks and names the parameter
  `record`, the review's clear facts (`review_record.field`), only towards a hub with `limits.api` 12 or more
  (`review_record.hub_takes`). The hub checks and stores the record itself (check H3f); it answers
  `{accepted: true}` (`Decision.review_record`) or the reason it stored none (`Decision.record_refused`): with a
  rejection the reason of its refusal, with an accepted verdict `not_core` or `not_kept`. The auto-merge class the
  record names (`automerge_class`) goes with the facts only towards a hub with `limits.api` 14 or more
  (`review_record.hub_takes_class`). Towards a hub of `limits.api` 21 they also name the session's task's newest read of
  the pull request on this device and say that this runner reads what a reason names (`review_record.read_field`,
  ADR-4405).
- `local_ci_record` (pull request records): for a `github.comment` that passed the local checks and posts a local CI
  report of schema `dfx-local-ci/v2`, the clear facts of its run (`local_ci_record.field`), only towards a hub with
  `limits.api` 13 or more that publishes `limits.local_ci_record` true, which it does exactly while its switches
  `pull_records` and `pull_records_local_ci` are on (`local_ci_record.hub_takes`). The hub checks and
  stores the record itself (check H3g); an accepted answer names `{accepted: true}` (`Decision.ci_record`),
  `{accepted: true, post: false}` while the record alone counts (`Decision.ci_alone`: no comment is posted) or the
  reason it stored none (`Decision.ci_refused`), which a rejection names as well while the record alone counts.
- `notice_record` (pull request records): for a `github.update_issue` or `github.update_pull_request` that passed the
  local checks and names the parameter `notice`, the notice's clear facts (`notice_record.field`), only towards a hub
  with `limits.api` 13 or more (`notice_record.hub_takes`). The hub checks and stores the session's
  notice record itself (check H3h); it answers `{accepted: true}` or the reason it stored none
  (`Decision.notice_refused`): with a rejection the reason of its refusal, with an accepted update `not_core` or
  `not_kept`.
- `release_record` (pull request records, kind `release`): for a `github.comment` that passed the local checks and names
  the parameter `release_record`, its clear facts (`release_record.field`), only towards a hub that publishes
  `limits.release_record` true (`release_record.hub_takes`). The hub checks and stores the record
  itself (check H3f); it answers `{accepted: true, post}` or the reason it stored none (`Decision.release_record`),
  which the pipeline keeps with the checks: with `post` false the executor posts no comment.
- `visual_record` and `visual_comment` (the visual review as a record): for a `review.verdict` with the parameter
  `visual`, the visual review's clear facts, and for a `github.comment` of a visual review comment its pull request
  (`review_record.visual_field`), only towards a hub with `limits.api` 13 or more (`review_record.hub_takes_visual`).
  The answer is `review_record` as above, `{accepted: true, decides: true}` when the record alone counts
  (`Decision.record_decides`), and a comment the record replaces is refused (`visual_recorded`).
- `plain_comment` (ADR-2925): for a `github.comment` whose text is a note and nothing the platform or a check reads
  (`pull_note.comment_field`), its repository and number, only towards a hub with `limits.api` 15 or more. The hub
  refuses it on a pull request of a coordinated core repository (`note_instead`): such a note goes to `pull.note`.
  Every record field goes through one table (`operations.record_fields.KINDS`): whether the hub takes the kind now
  (`record_fields.taken`), its facts (`record_fields.fields`), what the pipeline keeps of the answer and the sentence
  of a refusal (`record_fields.kept`, `record_fields.refusal`).
- `pull_page` (PR-2279): for a `github.create_pull_request`, and a `github.update_pull_request` that changes `body`,
  that passed the local checks, the repository as the session named it (`github.pull_page.facts_of`), only towards a
  hub with `limits.api` 11 or more that publishes its switch `pull_page_link` on (`limits.pull_page_link` true;
  `page_facts`, `pull_page.hub_takes`): with the switch off the registration names nothing more. The hub answers the
  address of the pull request's page without its number while its switch is on and it coordinates the repository
  (`Decision.pull_page`), which the pipeline keeps with the checks; the executor puts that line first in the text it
  writes.
- `git_mirror` (ADR-4717): for a `github.checkout`, `github.bundle` or `github.merge_base` that passed the local checks,
  the repository as the session named it, only towards a hub with `limits.api` 24 or more that answers this device
  tickets (`limits.git_mirror` true; `github.gitmirror_facts`). The hub answers `{url, ticket}` of the Git mirror for a
  repository it covers (`Decision.git_mirror`), which the pipeline keeps with the checks; without it the executor reads
  from GitHub.

`attribution(context, session, operation, params)` runs after the pre-checks of every operation: for
`subagent.request` with `github_identity`, the check that the task (its owner, ADR-636) may use that identity
(`github.identity.usable`; `identity_forbidden` otherwise, also when the hub refuses the record with `403`; a record
that is gone or refused is `identity_unavailable`).

The body is stored with the operation (`registration`), so every retry sends the same content and the hub answers a
repeat with `replayed:true` instead of `409 id_conflict`.

`Registrar.send(body, deadline)` posts until the hub decides: transport errors (hub unreachable, unverifiable
answers, answers outside the contract) and `429`/`5xx` refusals are retried with backoff (1 s doubling to 30 s,
±20 %, at least `Retry-After`); at `deadline` (10 min after the request reached the runner) it gives up (None, the
operation expires `hub_unreachable`). Any other refusal is final (`refused`): the hub will never record it.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from agent_runner import vm_size
from agent_runner.credentials import acting, identities
from agent_runner.credentials.cache import RecordRefused
from agent_runner.crypto import context as crypto_context
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import dispatch_facts as dispatch_pull
from agent_runner.github import (
    gitmirror_facts,
    identity,
    label_ci,
    merge_release,
    pull_page,
    ready_target,
    rerun_facts,
    review_once,
    rights,
)
from agent_runner.model.orders import ChildModel, Order, parse_model
from agent_runner.model.orders import parse as parse_order
from agent_runner.operations import (
    child_refusal,
    ci_rerun,
    contentfree,
    failures,
    local_ci_record,
    notice_record,
    pull_note,
    record_fields,
    records,
    release_record,
    review_pull,
    review_record,
    rules,
    rules_release,
)
from agent_runner.operations.dedupe import WINDOWS, dedupe_slot
from agent_runner.operations.extensions import CheckFailed, known_code
from agent_runner.operations.records import Operation
from agent_runner.orgs.keys import load_scope_key
from agent_runner.profiles.model import Profile
from agent_runner.profiles.model import parse as parse_profile
from agent_runner.sessions.desired import Program, named_program
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError
from agent_runner.sync.outbox import event_draft
from agent_runner.sync.seal import Sealer, check_draft

TARGET = "/v1/device/operations"
ANSWER_TARGET = "/v1/device/operations/answer"
"""Where the decision of a registration is asked for that the hub answered `queued` (ADR-5802)."""
ASK_FIRST_S, ASK_MOST_S = 0.25, 1.0
"""The pause before the first ask and the longest one: each is twice the one before, so the devices that wait at a
loaded hub add little to its load. The hub holds an ask for a moment itself."""
INVALID_TYPE = "invalid.type"
CHILD_TYPES = frozenset({"subagent.request", "subagent.instruct"})
"""The types whose `triggered_by` becomes the person of a child's instruction (module docstring)."""
TYPE_RE = re.compile(r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$")
TYPE_MAX = 64
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
)
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
STATES = frozenset({"accepted", "duplicate", "denied", "rejected"})
ORIGINAL_STATES = frozenset(
    {"received", "rejected", "accepted", "duplicate", "denied", "executing", "succeeded", "failed", "expired"}
)
REFUSED = "refused"
PERSON_REQUEST = "person.request"
TASK_CAPTURE = "task.capture"
REQUEST_TASK = "request_task_id"
"""The key of the task the hub captured for a `person.request` in the registration answer."""
CAPTURE_ANSWER = "capture"
"""The key of the hub's answer to an accepted `task.capture` in the registration answer and in the operation's `checked`
(the pipeline stores it, the executor returns it)."""
MAC_REQUEST = "mac.request"
MAC_TYPES = frozenset({MAC_REQUEST, "mac.release"})
MAC_BOOKING = "mac_booking"
"""The key of the hub's booking order (ADR-1106) in the registration answer and in the operation's `checked`."""


def hub_books_macs(desired: Mapping[str, Any] | None) -> bool:
    """The hub decides the bookings of dedicated Macs (ADR-1106): its desired state carries `mac_bookings`."""
    return desired is not None and isinstance(desired.get("mac_bookings"), list)


class NoKey(Exception):
    """The device holds no workgroup key yet (the reconcile loop fetches the wrap): registration waits."""


@dataclass(frozen=True)
class Built:
    body: dict[str, Any]
    size_exceeded: bool
    """The parameters did not fit into the params event (the operation is rejected locally)."""
    key_conflict: bool = False
    """The idempotency key was used for another request of the task (the operation is rejected locally)."""


@dataclass(frozen=True)
class Decision:
    state: str
    """`accepted`, `duplicate`, `denied`, `rejected`, or `refused` (a final refusal of the request itself)."""
    error_code: str | None = None
    duplicate_of: str | None = None
    original_state: str | None = None
    original_result_event_id: str | None = None
    child_session_id: str | None = None
    child_profile: Profile | None = None
    child_profile_named: bool = False
    """The answer carried `child_profile` (the registration named one); `child_profile` None then means every right."""
    status: int | None = None
    """HTTP status of a `refused` request."""
    request_task_id: str | None = None
    """`person.request` (ADR-351): the task the hub captured for the person."""
    capture: dict[str, Any] | None = None
    """`task.capture` (ADR-2778): the target of the entry, `{target, existing?}`."""
    note: dict[str, Any] | None = None
    """`pull.note` and `pull.note_list` (ADR-2925): the stored note, or the page of notes without their texts."""
    ci_start: dict[str, Any] | None = None
    """`ci.rerun` (ADR-889): the stored start of the named checks, or the error it was refused with."""
    rules_release: dict[str, Any] | None = None
    """`github.release_rules` (ADR-4767): the stored release, or the error it was refused with."""
    child_access: Order | None = None
    """The access order of the child of a `subagent.request` (ADR-818 section 5); None also when the hub made no
    decision (`child_access_named` tells the two apart)."""
    child_access_named: bool = False
    child_model: ChildModel | None = None
    """The model the hub decided the child's access for and whether it is required (`child_model` of the answer,
    next to `child_access`); None when the answer names none."""
    child_elsewhere: bool = False
    """`subagent.request` (ADR-631 section 7): the hub placed the child on another device."""
    child_vm_cpus: int | None = None
    """`subagent.request` (ADR-1085): the size of a new VM of the child (`child_vm_cpus`, the workgroup's
    `session_vm_cpus`; a size of some class table, the device's class judges it at the placement), None when the hub
    names none (a hub before the field, or a runner that did not announce `vm.cpus`)."""
    child_program: tuple[str, Program] | None = None
    """`subagent.request` (ADR-1027): the agent program of a child this device starts and the hub's decision for it
    (`child_program`); None for the first program."""
    milestone: dict[str, Any] | None = None
    """`milestone.*` (ADR-1049 section 8): the hub's answer, the result the executor returns (or its error)."""
    todo: dict[str, Any] | None = None
    """`task.todo_*` (pull-request-records.md): the hub's answer, the result the executor returns (or its error); for
    `task.complete` the hub's refusal while a to-do of the task is open, None otherwise."""
    merge_request: dict[str, Any] | None = None
    """`github.merge` (ADR-1905): the hub's answer - its merge request, or the refusal - which the executor returns."""
    mac_booking: dict[str, Any] | None = None
    """`mac.request` / `mac.release` (ADR-1106): the hub's booking order, which the executor carries out."""
    dispatch_pull: str | None = None
    """`github.workflow_dispatch` (ADR-1259 section 3): the link tag of the task's pull request the hub matched, which
    the executor carries out (`github.dispatch_facts.carried_out`)."""
    dispatch_refused: str | None = None
    """A refusal of `github.workflow_dispatch` by check H4c: the hub's reason (`dispatch_pull: {refused}`), whose
    sentence the session reads (`github.dispatch_facts.sentence`)."""
    rerun_refused: str | None = None
    """A refusal of `github.rerun` by check H4d: the hub's reason (`rerun_target: {refused}`), whose sentence the
    session reads (`github.rerun_facts.sentence`)."""
    ready_target: bool = False
    """`github.update_pull_request` (WP-29b of ADR-1932): the hub accepted the Ready its registration asked for and
    marks the draft ready itself; the executor writes nothing (`github.ready_target.carried_out`)."""
    ready_refused: str | None = None
    """A refusal of the Ready by check H3e: the hub's reason (`ready_target: {refused}`), whose sentence the session
    reads (`github.ready_target.message`)."""
    review_record: bool = False
    """`review.verdict` with `record`: the hub stored the review record its registration named (check H3f)."""
    record_decides: bool = False
    """`review.verdict` with `visual`: the hub stored the visual review record and it alone counts (`{accepted: true,
    decides: true}`, switches `records_decide` and `pull_records_visual_review`), so the session posts no visual review
    comment."""
    record_refused: str | None = None
    """The reason check H3f stored no review record (`review_record: {refused}`): with a rejection the reason of the
    refusal, with an accepted verdict `not_core` (the review stays a comment), `other_task` (another task gives the
    record) or `not_kept` (the session rules say what follows); the session reads its sentence
    (`operations.review_record.message`)."""
    record_named: dict[str, str] | None = None
    """What the hub named beside `record_refused`: the head it keeps, the task the pull request belongs to
    (`operations.review_record.names`); None without it."""
    ci_record: bool = False
    """`github.comment` of a local CI report: the hub stored the local CI record its registration named (check H3g)."""
    ci_refused: str | None = None
    """The reason check H3g stored no local CI record (`local_ci_record: {refused}`): of an accepted comment, or of
    the rejection while the record alone counts; the session reads its sentence (`operations.local_ci_record`)."""
    ci_alone: bool = False
    """The hub stored the local CI record and the record alone counts (`local_ci_record: {accepted: true, post:
    false}`): the executor posts no comment (`github.comments`)."""
    notice_refused: str | None = None
    """The reason the hub kept no notice record of an update with `notice` (`notice_record: {refused}`): with a
    rejection the reason of the refusal, with an accepted update `not_core` or `not_kept`; the session reads its
    sentence (`operations.notice_record.message`)."""
    release_record: dict[str, Any] | None = None
    """`github.comment` with `release_record`: the hub's answer (`operations.release_record.parse`) - `{accepted, post}`
    or `{refused}` with an accepted comment, `{refused}` with a rejection; None when it names none."""
    review_ended: bool = False
    """A refusal `params_invalid` of a `github.comment` or `web.request` by check H3b because the switch
    `records_decide` is on and the review record decides (`review_ended: true`,
    contracts/changes/PULL-RECORDS-REVIEW-ENDED.md): the session reads the sentence that names `review.verdict`
    (`failures.REVIEW_ENDED`); without it the neutral reason."""
    outdated_needs: str | None = None
    """A refusal `runner_outdated` (`agent_hub.compat`): the registration field the hub needs and this runner does not
    send (`runner_outdated: {needs}`), whose sentence the session reads (`failures.outdated_reason`)."""
    pull_page: str | None = None
    """`github.create_pull_request` / `github.update_pull_request` (PR-2279): the address of the pull request's page
    without its number, which the executor puts first in the text it writes; None when the hub answers none."""
    git_mirror: dict[str, str] | None = None
    """`github.checkout`, `github.bundle`, `github.merge_base` (ADR-4717): the address of the Git mirror and the ticket
    for the operation's repository, `{url, ticket}`; None when the hub answers none."""
    mac_refused: str | None = None
    """A refusal `workvm_unavailable` of a `mac.request` by the hub's step 5c (`mac_booking_refused`,
    contracts/changes/MAC-BOOKING-REFUSED.md): `pending` or `elsewhere`, whose sentence the session reads
    (`failures.MAC_REFUSALS`); None without it, the neutral reason."""
    child_refused: child_refusal.Refused | None = None
    """A refusal of a `subagent.request` by the hub's check H4b (`child_refused`, contracts/changes/CHILD-REFUSED.md):
    why, and what is allowed, which the session reads (`child_refusal.message`); None without it."""


OUTDATED = "runner_outdated"
"""The field of a refusal with the code `runner_outdated` (`{needs}`), answered only to a runner that announced
`code.runner_outdated` (`agent_runner.sync.ws.FEATURES`)."""
REVIEW_ENDED = "review_ended"
"""The flag of a refusal by check H3b of a review comment the review record replaces (`Decision.review_ended`),
answered only to a runner that announced `review.ended` (`agent_runner.sync.ws.FEATURES`)."""
MAC_REFUSED = "mac_booking_refused"
"""The reason of a refusal `workvm_unavailable` of a `mac.request` (`Decision.mac_refused`), answered only to a runner
that announced `mac.refusal` (`agent_runner.sync.ws.FEATURES`)."""
NEEDS_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def parse_outdated(value: object) -> str | None:
    """The field the hub needs of `runner_outdated: {needs}`, None without the field; ValueError for any other form."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {"needs"}:
        raise ValueError("decision")
    needs = value["needs"]
    if not isinstance(needs, str) or not NEEDS_RE.fullmatch(needs):
        raise ValueError("decision")
    return needs


async def attribution(context: Any, session: Any, operation: Operation, params: Mapping[str, Any]) -> dict[str, Any]:
    """The checked `github_identity` of a `subagent.request` (module docstring); empty otherwise."""
    chosen = params.get("github_identity")
    if operation.type != "subagent.request" or chosen is None:
        return {}
    user = acting.identity_user(operation)
    if user is None:
        raise identity.forbidden()
    try:
        record = await identities.meta(context, str(chosen))
    except HubRefusal as refusal:
        if refusal.status == 403:
            raise identity.forbidden() from None
        record = None
    except RecordRefused:
        record = None
    if record is None:
        raise CheckFailed("identity_unavailable", message="The GitHub identity is not connected.")
    if record.owner_kind == identities.USER and record.owner != user:
        raise identity.foreign(context, operation, "subagent")
    book = await identity.loaded(context)
    usable = await identity.usable_in(context, book, record, user=user, session=session)
    if usable is None:
        raise identity.forbidden()
    return {"github_identity": record.id}


def plain_type(op_type: str) -> str:
    return op_type if len(op_type) <= TYPE_MAX and TYPE_RE.fullmatch(op_type) else INVALID_TYPE


def _params_body(op: Operation, params: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"operation_id": op.id, "type": op.type, "params": dict(params)}
    if op.idempotency_key is not None:
        body["idempotency_key"] = op.idempotency_key
    return body


def params_draft(op: Operation, *, at: str, params: Mapping[str, Any]) -> dict[str, Any]:
    return event_draft(
        id=uuid7(),
        org=op.org_id,
        scope="wg",
        scope_id=op.wg_id,
        wg=op.wg_id,
        task=op.task_id,
        session=op.session_id,
        kind="operation.params",
        ref=op.id,
        ts=at,
        body=_params_body(op, params),
    )


async def build(
    conn: AsyncConnection[Any],
    *,
    sealer: Sealer,
    storage_key: bytes,
    op: Operation,
    at: str,
    error_code: str | None,
    params: Mapping[str, Any],
    extra: Mapping[str, object],
    attribution: Mapping[str, Any] | None = None,
    label_facts: bool = False,
    label_person: bool = False,
    review_facts: bool = False,
    review_models: bool = False,
    mac_facts: bool = False,
    release_names: tuple[frozenset[str], frozenset[str]] | None = None,
    github_api_url: str | None = None,
    dispatch_facts: bool = False,
    merge_targets: bool = False,
    ready_targets: bool = False,
    taken: frozenset[str] = frozenset(),
    todo_facts: bool = False,
    todo_texts: bool = False,
    page_facts: bool = False,
    mirror_targets: bool = False,
    rerun_targets: bool = False,
    review_pulls: bool = False,
    git_mirror: bool = False,
) -> Built:
    """The registration body (`NoKey` while the device holds no workgroup key); `label_facts`: the hub takes
    `label_ci` (`github.label_ci.hub_takes_facts`); `label_person`: it takes `person` in it
    (`github.label_ci.hub_takes_person`); `review_facts`: the hub takes `review_once`
    (`github.review_once.hub_takes_facts`); `review_models`: the hub takes `model` in `review_once`
    (`github.review_once.hub_takes_models`); `mac_facts`: the hub decides bookings of dedicated Macs
    (`hub_books_macs`); `release_names`: the release branches the hub sends (`github.merge_release.release_names`),
    with which a `github.merge` names `merge_release`; `github_api_url`: the runner's configured GitHub API, whose host
    the review facts of a `web.request` count as GitHub's (`review_once.github_hosts`); `dispatch_facts`: the hub takes
    `dispatch_pull` (`github.dispatch_facts.hub_takes_facts`); `merge_targets`: the hub takes `merge_target` and asks
    its own merge request for a `github.merge` (`github.merge_release.hub_takes_target`, ADR-1905); `ready_targets`:
    the hub takes `ready_target` (`github.ready_target.hub_takes`); `todo_facts`: the hub takes `task_todo` in a
    `task.complete` (`hub_takes_todos`); `todo_texts`: it names where the words of review to-dos stand
    (`hub_names_texts`); `page_facts`: the hub takes `pull_page` and publishes its switch
    `pull_page_link` on (`github.pull_page.hub_takes`, PR-2279); `mirror_targets`: the hub takes `mirror_target`
    (`github.rights.hub_takes`, ADR-2032); `rerun_targets`: the hub takes `rerun_target`
    (`github.rerun_facts.hub_takes`, ADR-3800); `review_pulls`: the hub takes `review_pull`
    (`operations.review_pull.hub_takes`, ADR-4487); `git_mirror`: the hub answers tickets of the Git mirror
    (`github.gitmirror_facts.hub_takes`, ADR-4717); `taken`: the kinds of record whose facts the hub
    takes now (`operations.record_fields.taken`), each named by its kind's field (`record_fields.fields`)."""
    noted = attribution or {}
    # the limit of the parameters stays the one of the whole parameters; the event carries their stored form, without
    # file contents (`contentfree.params`, owner decision of 2026-12-12)
    draft = params_draft(op, at=at, params=contentfree.params(op.type, op.params))
    size_exceeded = False
    try:
        check_draft(params_draft(op, at=at, params=op.params))
    except CryptoError as exc:
        draft = params_draft(op, at=at, params={})
        size_exceeded = exc.code == "size_exceeded"
        error_code = error_code or ("size_exceeded" if size_exceeded else "params_invalid")
    sealed = await sealer.seal(conn, draft)
    if sealed is None:
        raise NoKey(op.wg_id)
    header = sealed["header"]
    assert isinstance(header, Mapping)
    epoch = header["epoch"]
    assert isinstance(epoch, int)
    body: dict[str, Any] = {
        "operation_id": op.id,
        "session_id": op.session_id,
        "task_id": op.task_id,
        "wg_id": op.wg_id,
        "type": plain_type(op.type),
        "requested_at": op.requested_at if TIME_RE.fullmatch(op.requested_at) else at,
    }
    if op.actor_id is not None and not (op.actor_typed and op.type in CHILD_TYPES):
        body["triggered_by"] = op.actor_id
    chosen = noted.get("github_identity")
    if isinstance(chosen, str) and (op.type.startswith("github.") or op.type == "subagent.request"):
        body["github_identity"] = chosen
    child_profile = noted.get("child_profile")
    if isinstance(child_profile, str) and op.type == "subagent.request":
        body["child_profile"] = child_profile
    child_model = noted.get("child_model")
    if isinstance(child_model, str) and op.type == "subagent.request":
        body["child_model"] = child_model
    if error_code is not None:
        body.update({"local_check": "rejected", "error_code": error_code, "dedupe": None})
    else:
        key = await load_scope_key(conn, storage_key, "wg", op.wg_id, epoch)
        assert key is not None  # the sealer just used it
        slot = dedupe_slot(
            op.type,
            params,
            session_id=op.session_id,
            task_id=op.task_id,
            idempotency_key=op.idempotency_key,
            extra=extra,
            workgroup_key=key,
            epoch=epoch,
        )
        conflict = (
            slot is not None
            and op.type in WINDOWS
            and op.idempotency_key is not None
            and await records.key_conflict(conn, op, epoch=epoch, tag=str(slot["tag"]), window_s=WINDOWS[op.type])
        )
        if conflict:
            body.update({"local_check": "rejected", "error_code": "params_invalid", "dedupe": None})
            body["params_event"] = sealed
            return Built(body=body, size_exceeded=False, key_conflict=True)
        body.update({"local_check": "passed", "dedupe": slot})
        body.update(
            hub_facts(
                op.type,
                params,
                noted,
                label_facts=label_facts,
                label_person=label_person,
                release_names=release_names,
            )
        )
        body.update(target_field(op.type, params, workgroup_key=key, epoch=epoch) if merge_targets else {})
        reviews = review_field(
            op.type,
            params,
            noted,
            workgroup_key=key,
            epoch=epoch,
            github_api_url=github_api_url,
            models=review_models,
        )
        body.update(reviews if review_facts else {})
        body.update(await capture_field(conn, sealer, op, at=at, params=params))
        body.update(mac_field(op.type, params) if mac_facts else {})
        body.update(
            milestone_fields(op.type, params, workgroup_key=key, epoch=epoch)
            | dispatch_fields(op.type, params, noted, workgroup_key=key, epoch=epoch, enabled=dispatch_facts)
            | ready_field(op.type, noted, workgroup_key=key, epoch=epoch, enabled=ready_targets)
            | record_fields.fields(op.type, params, taken)
            | todo_fields(op.type, params, complete=todo_facts, texts=todo_texts)
            | pull_note.fields(op.type, params)
            | ci_rerun.fields(op.type, params)
            | rules_release.fields(op.type, params)
            | page_field(op.type, params, enabled=page_facts)
            | rights.field(op.type, params, enabled=mirror_targets)
            | rerun_facts.field(op.type, noted, enabled=rerun_targets)
            | gitmirror_facts.field(op.type, params, enabled=git_mirror)
        )
        body.update(await _read_field(conn, op, params, body) if record_fields.REVIEW_READ in taken else {})
        body.update(
            await review_pull.field(
                conn,
                op.type,
                params,
                storage_key=storage_key,
                wg_id=op.wg_id,
                epoch=epoch,
                workgroup_key=key,
                enabled=review_pulls,
            )
        )
    body["params_event"] = sealed
    return Built(body=body, size_exceeded=size_exceeded)


async def _read_field(
    conn: AsyncConnection[Any], op: Operation, params: Mapping[str, Any], body: Mapping[str, Any]
) -> dict[str, Any]:
    """`review_record` of the registration `body` with the task's newest read of the pull request on this device
    (`records.pull_read`, `review_record.read_field`, ADR-4405); empty for a registration without one."""
    facts = body.get(review_record.DATA)
    if facts is None:
        return {}
    read = await records.pull_read(conn, op.task_id, str(params["repo"]), int(params["number"]))
    return {review_record.DATA: review_record.read_field(facts, read)}


def hub_facts(
    op_type: str,
    params: Mapping[str, Any],
    noted: Mapping[str, Any],
    *,
    label_facts: bool,
    label_person: bool = False,
    release_names: tuple[frozenset[str], frozenset[str]] | None,
) -> dict[str, Any]:
    """The facts a checked registration names in plaintext for the hub's refusals (module docstring): `label_ci` of a
    type that sets labels (`label_facts`, with `person` for a hub that takes it, `label_person`) and `merge_release` of
    a `github.merge` (`release_names`)."""
    found: dict[str, Any] = {}
    facts = label_ci.web_facts(params).registration() if op_type == label_ci.WEB else noted.get(label_ci.DATA)
    if label_facts and isinstance(facts, Mapping) and op_type in label_ci.HUB_TYPES:
        names = ("requested", "present", "review1", *(("person",) if label_person else ()))
        found[label_ci.DATA] = {name: facts.get(name) for name in names}
    if release_names is not None and op_type == merge_release.TYPE:
        found[merge_release.FACTS] = merge_release.release_facts(noted.get(merge_release.BRANCHES), release_names)
    return found


def review_field(
    op_type: str,
    params: Mapping[str, Any],
    noted: Mapping[str, Any],
    *,
    workgroup_key: bytes,
    epoch: int,
    github_api_url: str | None = None,
    models: bool = False,
) -> dict[str, Any]:
    """`review_once` of a type that can write a review comment (module docstring): the facts of the pre-check data, for
    a `web.request` those of its parameters (`review_once.web_facts`); empty for every other type. The `model` of a
    Review 2 and of each posted review only with `models` (a hub of `limits.api` 7, `review_once.hub_takes_models`;
    towards an older hub exactly the fields it knows, `review_once.registration`). A review comment
    names its pull request as `pull`: the epoch and tag of `crypto.pr_link_tag` of repository and number under the
    workgroup's current key, as a link of a pull request is named (`milestone_fields`), so the hub keeps one review of
    a kind per pull request, head and result without reading either (`agent_hub.operations.reviews.claim`)."""
    found = (
        review_once.web_facts(params, github_api_url).registration()
        if op_type == review_once.WEB
        else noted.get(review_once.DATA)
    )
    if op_type not in review_once.HUB_TYPES or not isinstance(found, Mapping):
        return {}
    pull = None
    repo, number = params.get("repo"), params.get("number")
    if (
        op_type == review_once.COMMENT
        and found.get("review") is True
        and isinstance(repo, str)
        and isinstance(number, int)
    ):
        tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(workgroup_key), repo, number)
        pull = {"epoch": epoch, "tag": tag}
    return {review_once.DATA: {**review_once.registration(found, models=models), "pull": pull}}


def target_field(op_type: str, params: Mapping[str, Any], *, workgroup_key: bytes, epoch: int) -> dict[str, Any]:
    """`merge_target` of a `github.merge` (module docstring, ADR-1905): its pull request and head, and the pull
    request's link tag under the workgroup's current key, as a link row names it (`crypto.pr_link_tag`) - the hub reads
    the person's opt-out of the link by it; empty for every other type."""
    if op_type != merge_release.TYPE:
        return {}
    found = merge_release.target_of(params)
    tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(workgroup_key), found["repo"], found["number"])
    return {merge_release.TARGET: {**found, "pull": {"epoch": epoch, "tag": tag}}}


def mac_field(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`mac_booking` of a `mac.request` (module docstring): its duration in plaintext, empty without an integer
    duration; nothing for every other type."""
    if op_type != MAC_REQUEST:
        return {}
    minutes = params.get("duration_minutes")
    return {MAC_BOOKING: {"duration_minutes": minutes} if isinstance(minutes, int) else {}}


REASON_LINE = "\n\nWhy only a person can settle it (ADR-2194): {reason}"
"""The line that carries the `reason` of a `person.request` to the person it asks: the end of the captured task's
description, so the recipient sees why only a person can answer (ADR-2194, "Question gate"). The reason's name as the
session gave it; which names count is the hub's rule, the device names none of its own (rule E-76)."""


def described(params: Mapping[str, Any]) -> str:
    """The description of the task captured for the person: the request's text, then its reason when it names one."""
    text, reason = str(params["text"]), params.get("reason")
    return text if not isinstance(reason, str) else text + REASON_LINE.format(reason=reason)


async def capture_field(
    conn: AsyncConnection[Any], sealer: Sealer, op: Operation, *, at: str, params: Mapping[str, Any]
) -> dict[str, Any]:
    """The task an accepted registration captures, as the field of its type; empty for every other type."""
    if op.type == PERSON_REQUEST:
        return {"person_request": await person_request(conn, sealer, op, at=at, params=params)}
    if op.type == TASK_CAPTURE:
        return {"task_capture": await task_capture(conn, sealer, op, at=at, params=params)}
    return {}


async def person_request(
    conn: AsyncConnection[Any], sealer: Sealer, op: Operation, *, at: str, params: Mapping[str, Any]
) -> dict[str, Any]:
    """The `person_request` of a checked `person.request` (ADR-351): a new task (`new_task`; the description with the
    request's reason, `described`), the person and the urgency."""
    found = await new_task(conn, sealer, op, at=at, title=params["title"], description=described(params))
    found["assignee_id"] = params["person"]
    if "urgency" in params:
        found["urgency"] = params["urgency"]
    return found


async def new_task(
    conn: AsyncConnection[Any], sealer: Sealer, op: Operation, *, at: str, title: object, description: str
) -> dict[str, Any]:
    """The task a registration asks the hub to capture: a new task ID and the task's `task.meta` `{title, description}`
    sealed and signed by this device, written once with the registration so that every retry names the same task."""
    task_id = uuid7()
    draft = event_draft(
        id=uuid7(),
        org=op.org_id,
        scope="wg",
        scope_id=op.wg_id,
        wg=op.wg_id,
        task=task_id,
        kind="task.meta",
        ts=at,
        body={"title": title, "description": description},
    )
    meta = await sealer.seal(conn, draft)
    if meta is None:
        raise NoKey(op.wg_id)
    return {"task_id": task_id, "meta_event": meta}


async def task_capture(
    conn: AsyncConnection[Any], sealer: Sealer, op: Operation, *, at: str, params: Mapping[str, Any]
) -> dict[str, Any]:
    """The `task_capture` of a checked `task.capture` (module docstring, ADR-2778): the entry and the target the request
    names, else a new task (`new_task`; the description ends with the entry, `rules.entry_line`)."""
    found = {name: params[name] for name in ("repo", "list", "entry", "task_id", "number") if name in params}
    if "title" in params:
        described_entry = str(params["text"]) + rules.entry_line(params)
        found["new"] = await new_task(conn, sealer, op, at=at, title=params["title"], description=described_entry)
    return found


MILESTONE_ANSWER = "milestone"
"""The key of the hub's answer to an accepted `milestone.*` in the operation's `checked` (the pipeline stores it, the
executor returns it)."""
MILESTONE_QUERY = {"milestone.list": ("state",), "milestone.show": ("milestone_id",)}
"""The milestone types the hub answers from `milestone_query`, with the parameters it carries (ADR-1049 section 8)."""


def milestone_fields(op_type: str, params: Mapping[str, Any], *, workgroup_key: bytes, epoch: int) -> dict[str, Any]:
    """The clear fields of a checked `milestone.*` (ADR-1049 section 8; empty for every other type): the list's state
    or the milestone to show as `milestone_query`, the milestone to link to as `milestone_link` - for `link_pr` with
    the epoch and tag of the task's link row of the pull request, `crypto.pr_link_tag` of repository and number under
    the workgroup's current key, as this device registers a link (`contexts.prlinks`); both stay sealed in the
    parameters."""
    if op_type in MILESTONE_QUERY:
        return {"milestone_query": {name: params[name] for name in MILESTONE_QUERY[op_type] if name in params}}
    if op_type == "milestone.link_task":
        return {"milestone_link": {"milestone_id": params["milestone_id"]}}
    if op_type == "milestone.link_pr":
        tag = crypto_context.pr_link_tag(crypto_context.pr_link_key(workgroup_key), params["repo"], params["number"])
        return {"milestone_link": {"milestone_id": params["milestone_id"], "epoch": epoch, "tag": tag}}
    return {}


TODO_ANSWER = "todo"
"""The key of the hub's answer to an accepted `task.todo_*`, and of its refusal of a `task.complete` while a to-do is
open, in the operation's `checked` (the pipeline stores it, the executor returns it or fails with it)."""
TODO_HUB_API = 10
"""The `limits.api` of a hub that takes `task_todo` in a registration of `task.complete` (`hub_takes_todos`)."""
TODO_TEXTS_API = 22
"""The `limits.api` of a hub that names where the words of review to-dos stand (`hub_names_texts`)."""
TODO_FIELDS = {
    "task.todo_list": ("after",),
    "task.todo_add": (),
    "task.todo_done": ("todo_id", "repo", "number", "head_sha"),
    "task.todo_drop": ("todo_id",),
}
"""The to-do types (pull-request-records.md, switch `task_todos` of the hub) with the parameters they carry in clear;
the text of `task.todo_add` stays sealed, and the to-do's ID is the operation's ID."""


def _hub_api(desired: Mapping[str, Any] | None) -> int:
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def hub_takes_todos(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `task_todo` in a registration of `task.complete` (`limits.api` `TODO_HUB_API` or more)."""
    return _hub_api(desired) >= TODO_HUB_API


def hub_names_texts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `texts` in the `task_todo` of a `task.todo_list` and answers `review_texts` (`limits.api`
    `TODO_TEXTS_API` or more)."""
    return _hub_api(desired) >= TODO_TEXTS_API


def todo_fields(op_type: str, params: Mapping[str, Any], *, complete: bool, texts: bool = False) -> dict[str, Any]:
    """The clear field `task_todo` of a checked to-do type, and of a `task.complete` towards a hub that takes it
    (`complete`, `hub_takes_todos`): the hub answers a to-do type from it and refuses the completion while a to-do of
    the task is open; empty for every other type. A `task.todo_list` asks with `texts` where the words of its review
    to-dos stand, only towards a hub that takes it (`hub_names_texts`)."""
    if op_type in TODO_FIELDS:
        named = {name: params[name] for name in TODO_FIELDS[op_type] if name in params}
        return {"task_todo": named | ({"texts": True} if texts and op_type == "task.todo_list" else {})}
    if op_type == "task.complete" and complete:
        return {"task_todo": {}}
    return {}


def dispatch_fields(
    op_type: str,
    params: Mapping[str, Any],
    noted: Mapping[str, Any],
    *,
    workgroup_key: bytes,
    epoch: int,
    enabled: bool,
) -> dict[str, Any]:
    """`dispatch_pull` of a checked `github.workflow_dispatch` towards a hub that takes it (`enabled`; ADR-1259 section
    3; empty otherwise and for every other type): the link tags of the pull requests its pre-check read (`noted`, the
    pre-check data) under the workgroup's current key."""
    pulls = noted.get(dispatch_pull.DATA)
    if not enabled or op_type != dispatch_pull.TYPE or not isinstance(pulls, list):
        return {}
    workflow = noted.get(dispatch_pull.WORKFLOW)
    facts = dispatch_pull.registration(
        str(params["repo"]),
        pulls,
        workgroup_key=workgroup_key,
        epoch=epoch,
        workflow=workflow if isinstance(workflow, str) else None,
        light=noted.get(dispatch_pull.LIGHT) is True,
    )
    return {dispatch_pull.DATA: facts}


def ready_field(
    op_type: str, noted: Mapping[str, Any], *, workgroup_key: bytes, epoch: int, enabled: bool
) -> dict[str, Any]:
    """`ready_target` of a checked `github.update_pull_request` towards a hub that takes it (`enabled`; WP-29b of
    ADR-1932; empty otherwise and for every other type): the target its pre-check named (`noted`), with the pull
    request's link tag under the workgroup's current key (`github.ready_target.registration`)."""
    if not enabled or op_type != ready_target.TYPE:
        return {}
    found = ready_target.registration(noted.get(ready_target.DATA), workgroup_key=workgroup_key, epoch=epoch)
    return {} if found is None else {ready_target.DATA: found}


def page_field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`pull_page` of a checked pull request write towards a hub that takes it with its switch on (`enabled`,
    `github.pull_page.hub_takes`; PR-2279; empty otherwise and
    for every other operation): the repository as the session named it (`github.pull_page.facts_of`)."""
    found = pull_page.facts_of(op_type, params) if enabled else None
    return {} if found is None else {pull_page.DATA: found}


def _uuid(value: object) -> str:
    if not isinstance(value, str) or not UUID_RE.fullmatch(value):
        raise ValueError("uuid")
    return value


DECISION_FIELDS = frozenset(
    {
        "state",
        "replayed",
        "error_code",
        "duplicate_of",
        "original",
        "child_session_id",
        "child_profile",
        "child_access",
        "child_model",
        REQUEST_TASK,
        "child_elsewhere",
        "child_vm_cpus",
        "child_program",
        "milestone",
        TODO_ANSWER,
        CAPTURE_ANSWER,
        pull_note.ANSWER,
        ci_rerun.ANSWER,
        rules_release.ANSWER,
        merge_release.ANSWER,
        MAC_BOOKING,
        dispatch_pull.DATA,
        ready_target.DATA,
        review_record.DATA,
        local_ci_record.DATA,
        notice_record.DATA,
        release_record.DATA,
        pull_page.DATA,
        gitmirror_facts.DATA,
        rerun_facts.DATA,
        OUTDATED,
        REVIEW_ENDED,
        MAC_REFUSED,
        child_refusal.FIELD,
    }
)
ACCEPTED_FIELDS = DECISION_FIELDS - {
    "error_code",
    "duplicate_of",
    "original",
    rerun_facts.DATA,
    OUTDATED,
    REVIEW_ENDED,
    MAC_REFUSED,
    child_refusal.FIELD,
}
"""The fields of an accepted decision."""
REFUSED_FIELDS = frozenset(
    {
        "state",
        "replayed",
        "error_code",
        dispatch_pull.DATA,
        ready_target.DATA,
        review_record.DATA,
        local_ci_record.DATA,
        notice_record.DATA,
        release_record.DATA,
        rerun_facts.DATA,
        OUTDATED,
        REVIEW_ENDED,
        MAC_REFUSED,
        child_refusal.FIELD,
    }
)
"""The fields of a rejected or denied decision; `local_ci_record` names the refusal of H3g while the record alone
counts, `notice_record` the refusal of H3h, `release_record` the refusal of H3f (release), `review_ended` the end of a
review comment by H3b."""
CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
"""The form of an operation error code (`contracts/enums/operation-error-codes.json`). A refusal with a code of this
form that this runner does not know yet (a newer hub's) is still the hub's decision: the operation ends at once with
`upstream_error` (`known_code`), never retried as an invalid answer until it expires as `hub_unreachable` ten minutes
later - as every `github.update_pull_request` of the runners without ADR-983 did on 2026-12-14 (`label_forbidden`)."""


def parse_booking(value: object) -> dict[str, Any] | None:
    """The hub's booking order (`api/device-operations.response.json` `mac_booking`): `{booking_id}` for a release,
    with `ends_at`, `minimum_hours` and `holder_seq` for a request; ValueError for any other form."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or not isinstance(value.get("booking_id"), str):
        raise ValueError("decision")
    if not UUID_RE.fullmatch(str(value["booking_id"])):
        raise ValueError("decision")
    if set(value) == {"booking_id"}:
        return {"booking_id": value["booking_id"]}
    hours, ends, seq = value.get("minimum_hours"), value.get("ends_at"), value.get("holder_seq")
    if set(value) != {"booking_id", "ends_at", "minimum_hours", "holder_seq"} or not isinstance(ends, str):
        raise ValueError("decision")
    if not TIME_RE.fullmatch(ends) or type(hours) is not int or not 24 <= hours <= 10080:
        raise ValueError("decision")
    if type(seq) is not int or seq < 1:
        raise ValueError("decision")
    return {"booking_id": value["booking_id"], "ends_at": ends, "minimum_hours": hours, "holder_seq": seq}


def _mapping(value: object) -> Mapping[str, Any] | None:
    """An answer object of the decision (`milestone`, `todo`, `merge_request`, `capture`, `note`,
    `ci_start`, `rules_release`), None when absent;
    ValueError for one that is no object."""
    if value is not None and not isinstance(value, Mapping):
        raise ValueError("decision")
    return value


def _child_program(data: Mapping[str, object], child: object, elsewhere: object) -> tuple[str, Program] | None:
    """The agent program the hub named for the child, only with a child this device starts; ValueError elsewhere."""
    program = named_program(data.get("child_program"))
    if program is not None and (child is None or elsewhere is not None):
        raise ValueError("decision")
    return program


def parse_decision(data: Mapping[str, object]) -> Decision:
    """The hub's decision (`api/device-operations.response.json`); ValueError for anything else."""
    state = data.get("state")
    extra = set(data) - DECISION_FIELDS
    if state not in STATES or extra or ("replayed" in data and not isinstance(data["replayed"], bool)):
        raise ValueError("decision")
    if state == "accepted":
        if set(data) - ACCEPTED_FIELDS:
            raise ValueError("decision")
        child = data.get("child_session_id")
        named = "child_profile" in data
        captured = data.get(REQUEST_TASK)
        ordered = data.get("child_access")
        elsewhere = data.get("child_elsewhere")
        if elsewhere is not None and (elsewhere is not True or child is None):
            raise ValueError("decision")  # the contract's const true, only with the child
        milestone, todo, merged, assigned, noted, started, released = (
            _mapping(data.get(name))
            for name in (
                "milestone",
                TODO_ANSWER,
                merge_release.ANSWER,
                CAPTURE_ANSWER,
                pull_note.ANSWER,
                ci_rerun.ANSWER,
                rules_release.ANSWER,
            )
        )
        booked = parse_booking(data.get(MAC_BOOKING))
        recorded, unrecorded = review_record.parse(data.get(review_record.DATA))
        ci_stored, ci_unstored = local_ci_record.parse(data.get(local_ci_record.DATA))
        cpus = data.get("child_vm_cpus")
        if cpus is not None and (child is None or type(cpus) is not int or cpus not in vm_size.ALL_SIZES):
            raise ValueError("decision")  # a size of some class table, only with the child
        program = _child_program(data, child, elsewhere)
        return Decision(
            "accepted",
            child_session_id=None if child is None else _uuid(child),
            child_profile=parse_profile(data.get("child_profile")) if named else None,
            child_profile_named=named,
            request_task_id=None if captured is None else _uuid(captured),
            child_access=None if ordered is None else parse_order(ordered),
            child_access_named="child_access" in data,
            child_model=parse_model(data["child_model"]) if "child_model" in data else None,
            child_elsewhere=elsewhere is not None,
            child_vm_cpus=cpus,
            child_program=program,
            milestone=None if milestone is None else dict(milestone),
            todo=None if todo is None else dict(todo),
            merge_request=None if merged is None else dict(merged),
            capture=None if assigned is None else dict(assigned),
            note=None if noted is None else dict(noted),
            ci_start=None if started is None else dict(started),
            rules_release=None if released is None else dict(released),
            mac_booking=booked,
            dispatch_pull=dispatch_pull.parse(data.get(dispatch_pull.DATA)),
            ready_target=ready_target.parse(data.get(ready_target.DATA)),
            review_record=recorded,
            record_decides=review_record.decides(data.get(review_record.DATA)),
            record_refused=unrecorded,
            record_named=review_record.names(data.get(review_record.DATA)) or None,
            ci_record=ci_stored,
            ci_refused=ci_unstored,
            ci_alone=data.get(local_ci_record.DATA) == local_ci_record.ALONE,
            notice_refused=notice_record.parse_refused(data.get(notice_record.DATA)),
            release_record=release_record.parse(data.get(release_record.DATA)),
            pull_page=pull_page.parse(data.get(pull_page.DATA)),
            git_mirror=gitmirror_facts.parse(data.get(gitmirror_facts.DATA)),
        )
    if state == "duplicate":
        original = data.get("original")
        if set(data) - {"state", "replayed", "duplicate_of", "original"} or not isinstance(original, Mapping):
            raise ValueError("decision")
        if set(original) - {"state", "result_event_id"} or original.get("state") not in ORIGINAL_STATES:
            raise ValueError("decision")
        event_id = original.get("result_event_id")
        return Decision(
            "duplicate",
            duplicate_of=_uuid(data.get("duplicate_of")),
            original_state=str(original["state"]),
            original_result_event_id=None if event_id is None else _uuid(event_id),
        )
    code = data.get("error_code")
    if set(data) - REFUSED_FIELDS or not isinstance(code, str) or not CODE_RE.fullmatch(code):
        raise ValueError("decision")
    refused = dispatch_pull.parse_refused(data.get(dispatch_pull.DATA))
    needs = parse_outdated(data.get(OUTDATED))
    if needs is not None and code != OUTDATED:
        raise ValueError("decision")  # the contract: the field only with the code
    ended = data.get(REVIEW_ENDED)
    if REVIEW_ENDED in data and (ended is not True or (state, code) != ("rejected", "params_invalid")):
        raise ValueError("decision")  # the contract: const true, only on a rejection params_invalid of check H3b
    mac_refused = data.get(MAC_REFUSED)
    if MAC_REFUSED in data and (
        not isinstance(mac_refused, str)  # a list or an object is no key of the table: no TypeError, a bad decision
        or mac_refused not in failures.MAC_REFUSALS
        or (state, code) != ("rejected", "workvm_unavailable")
    ):
        raise ValueError("decision")  # the contract: pending or elsewhere, only on a rejection workvm_unavailable
    return Decision(
        str(state),
        error_code=known_code(code),
        dispatch_refused=refused,
        rerun_refused=rerun_facts.parse_refused(data.get(rerun_facts.DATA)),
        outdated_needs=needs,
        ready_refused=ready_target.parse_refused(data.get(ready_target.DATA)),
        record_refused=review_record.parse_refused(data.get(review_record.DATA)),
        record_named=review_record.names(data.get(review_record.DATA)) or None,
        ci_refused=local_ci_record.parse_refused(data.get(local_ci_record.DATA)),
        notice_refused=notice_record.parse_refused(data.get(notice_record.DATA)),
        release_record=_refusal(release_record.parse_refused(data.get(release_record.DATA))),
        review_ended=ended is True,
        mac_refused=None if mac_refused is None else str(mac_refused),
        child_refused=child_refusal.parse(data, state, code),
    )


def _refusal(reason: str | None) -> dict[str, Any] | None:
    """The kept form of a rejection's `release_record` (`{refused}`), None without one."""
    return None if reason is None else {"refused": reason}


def hub_answers_later(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `later` in a registration (ADR-5802): its desired state says `operation_answers_later: true`."""
    return desired is not None and desired.get("operation_answers_later") is True


def _queued(data: Any) -> bool:
    """The hub took the registration and has not decided it yet (`{queued: <operation_id>}`)."""
    if not isinstance(data, Mapping) or "queued" not in data:
        return False
    if set(data) != {"queued"}:
        raise ValueError("decision")
    _uuid(data["queued"])
    return True


class Registrar:
    def __init__(
        self,
        client: HubClient,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        random: Callable[[], float],
        log: Callable[[str], None],
        later: Callable[[], bool] = lambda: False,
    ) -> None:
        """`later`: whether the hub's newest desired state lets a registration be answered later."""
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self.random = random
        self.log = log
        self.later = later

    async def _ask(self, operation_id: str, body: Mapping[str, Any], deadline: float) -> Any:
        """One registration up to the hub's answer: with `later` the hub may answer `queued`, and the decision is asked
        for until it is there or `deadline` passed (then the last answer, still `queued`). A hub that no longer holds
        the registration (404: it restarted) gets it again with the next try, as after a lost answer."""
        if not self.later():
            return await self.client.request("POST", TARGET, dict(body))
        try:
            answer = await self.client.request("POST", TARGET, {**body, "later": True})
        except HubRefusal as exc:
            if exc.status != 400 or exc.code != "request_invalid":
                raise
            # a hub put back to a version before `later`; a body it refuses for another reason is refused again
            return await self.client.request("POST", TARGET, dict(body))
        pause = ASK_FIRST_S
        while _queued(answer) and self.clock() < deadline:
            await self.sleep(min(pause, max(0.0, deadline - self.clock())))
            pause = min(ASK_MOST_S, 2 * pause)
            try:
                answer = await self.client.request("POST", ANSWER_TARGET, {"operation_id": operation_id})
            except HubRefusal as exc:
                if exc.status != 404:
                    raise
                raise HubTransportError("registration_not_held") from exc
        return answer

    async def send(self, operation_id: str, body: Mapping[str, Any], deadline: float) -> Decision | None:
        """The hub's decision, or None when `deadline` (pipeline clock) passed without one."""
        backoff = Backoff(random=self.random)
        while True:
            try:
                answer = await self._ask(operation_id, body, deadline)
                if _queued(answer):
                    self.log(f"runner.operations register_retry operation_id={operation_id} reason=queued")
                    return None
                return parse_decision(answer)
            except HubTransportError as exc:
                delay, reason = backoff.next(), exc.reason
            except HubRefusal as exc:
                if exc.status != 429 and exc.status < 500:
                    return Decision(REFUSED, error_code=exc.code, status=exc.status)
                delay, reason = max(backoff.next(), float(exc.retry_after or 0)), exc.code
            except ValueError:
                delay, reason = backoff.next(), "decision_invalid"
            remaining = deadline - self.clock()
            self.log(f"runner.operations register_retry operation_id={operation_id} reason={reason}")
            if remaining <= 0:
                return None
            await self.sleep(min(delay, remaining))
