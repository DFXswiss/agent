"""The operation pipeline "register-then-execute" (05-runner.md section 12 steps 2-7; 03-api.md sections 8.1, 8.3, 9,
12; 04-crypto.md section 4.10; ADR-012).

`Pipeline` (one per daemon, `pipeline_for(context)`) works every operation the journal handler recorded
(`journal.py`, state `received`) to its end, each in its own asyncio task, woken by `NOTIFY runner_operation` (task
`operations`) and by a scan every `PERIOD_S`:

1. **Checks** (`_check`): workgroup settings of the latest verified `settings.workgroup` event (defaults otherwise),
   whether a GitHub identity may be available for the task (`github.identity.available`, KOR-47; the task owner's
   records, `credentials.acting.identity_user`, KONZEPT E-72: the agent acts as the agent of its task, whoever started
   the turn), the task's commits, then the formal checks (`checks.check`), the type enabled on this device (an
   executor, and a pre-check for `extensions.NEEDS_PRECHECK`, else `unknown_type`), the type's pre-check
   (`extensions.PRECHECKS`; any error other than `CheckFailed` is `upstream_error`, except `github.app.NotInstalled` -
   the company account's GitHub App is not installed on the repository, ADR-681 - which is `repo_not_accessible` with
   the next step to install it, `ops.not_installed`, held like every access refusal; every `github.*` pre-check first
   resolves the identity the operation acts with, `github.identity`) and the attribution (`register.attribution`: the
   identity of a `subagent.request`). The guest's `local_check:"rejected"` skips them: its error is binding. The
   acting user of the turn (`operation.actor_id`) is only named in the audit (`triggered_by`); an operation without one
   is checked and run like any other.

0. **A move** (ADR-631, `sessions.moving`): an operation the gate of a cut decision or the leaving mark of a released
   session refused when it was recorded (`operations.journal`), or that the pipeline takes up while the task's gate is
   closed or its session leaves (`Moves.closed`), or whose session or main session was released or cut here and still
   stops (`moving.session_moving`, from the store: also after a restart), ends `expired` before any check or
   registration (`_moved`, `_moving`): the hub never knows it, the session gets `failed` `upstream_error`, retryable,
   with `MOVING`.

1a. **Hold** (`_hold`, KOR-25, 05-runner.md section 12 step 3): a `github.*` operation whose checks fail only with
   `github_not_connected` is not registered but held (state `received`, `held_*` columns of migration 0012): `until`
   = the request plus `HOLD_S`, and one `session.status` event `{state:"waiting", waiting_for:"github_connection",
   operation_id, operation_type, repo?, for_user, until}` (`for_user`: the task owner, who is asked to connect;
   device-authored, workgroup scope of the session; only checked
   values: a known type, a repository of valid form, device times). Every scan checks it again, and a stored `github`
   credential of anyone wakes the pipeline at once (`credentials.cache.subscribe_stored`), as does a key that opens one
   (`keys_stored`); when the check no longer
   fails with that code the hold ends and the operation goes on (the session's MCP call answered `pending` after 20 s,
   so the result comes with `operation.finished`). At `until` the hold ends with `github_not_connected` and
   `TIMEOUT_MESSAGES` (registered `rejected` like every local rejection). A held operation whose session ended
   (`SESSION_ENDED`; closing a task stops its sessions) is released and registered `rejected` with `not_found`, so it
   never runs. A check refused with the GitHub state of the device as it was (a revoked token, `401`, or no usable
   identity) is remembered by the generation of that state (`held_credential` = `credentials.identities.generation`:
   every cached `github` and identity record with its version, the choices and defaults, KOR-47, and the credential
   keys that open the records): the checks are skipped - no request with the refused token - until any of them changed.
   **Repository access** (KOR-65, rule E-29): a check that fails with `repo_not_accessible` and a next step
   (`github.reach`: the resolved identity's connection does not see the repository, an organisation restricts OAuth
   Apps or classic tokens, SAML single sign-on) is held the same way with the reason `github_access`; its `waiting`
   event carries `next` (`held_next`). The access is checked again at most every `ACCESS_RECHECK_S` (an installation,
   an approval or an authorisation at GitHub changes nothing the runner sees) and at once when the GitHub generation
   changes; a changed reason or step (connected, but no access yet) is announced again. At `until` the operation is
   rejected with the timeout text followed by the step.
   Flood limits per session: at most `HOLD_MAX` held at a time (more are rejected at once with `FULL_MESSAGES`), at
   most one `waiting` event per reason per `WAITING_EVERY_S` (a held operation whose event was left out gets it at a
   later scan). The state lives in the store, so a restarted daemon goes on with it.
   **GitHub's quota** (HOT-52): a check that fails while the GitHub account's request quota is used up (the client
   noted it, `github.quota.NOTE`) is held the same way with the reason `github_quota`, whatever the code of the
   failure: until `QUOTA_HOLD_S` after the request, checked again once the wait the client noted has passed - the
   quota's reset, or below a floor of the hub the end of the hub's view that named it, or below the daemon's own floor
   at most `quota.OWN_FLOOR_RECHECK_S` (`quota.Budget.recheck`) - with no request to GitHub before, then it goes on by
   itself or is held again. Nobody is asked to do anything, so there is no `waiting` event and no `HOLD_MAX`; at
   `until` it is rejected with `QUOTA_TIMEOUT`. A check that failed with `upstream_error` after a request found GitHub
   unreachable or failing (`quota.Note.transient`; after a reset every waiting step asks at once) is held the same way
   with the reason `github_unavailable` and checked again after `UNAVAILABLE_RECHECK_S`.
   **Telling it** (HOT-52, `GITHUB_WAITS`): while an operation waits for GitHub (held, or an executor waiting for the
   reset), its `pending` answer carries `waiting {reason, until, message}` (`waiting_of`); a guest that knows it
   (`guest_features.WAITING`) gets that answer at once (`_tell_waiting`) and the final one with `operation.finished`;
   the earliest end of a session's quota waits goes to the hub (`session_wait` with `cause: github_quota`,
   `_report_wait`), whose overview shows `pending/github_wait` with that time.
   An operation whose VM waits for room (`vm_wait`, contracts/changes/VM-ROOM-WAITING.md) is told the same way: the
   reason `vm_room`, the hub's sentence with the figures, and when the wait ends.
   A `subagent.request` whose child does not run yet (`start_wait`, contracts/changes/SUBAGENT-START-WAITING.md) names
   the reason `subagent_start` in its `pending` answer: the sentence of the hub's reason, and the next look.
2. **Registration** (`register.build`, `register.Registrar`): the encrypted `operation.params` event, the dedupe
   tag with the current workgroup epoch (an idempotency key reused for other content is `params_invalid`, KOR-28),
   `local_check` and the error code, stored before the first attempt; posted
   with backoff while the hub is unreachable. While the device holds no workgroup key the registration waits for it.
   No decision 10 min after the request reached the runner (after the end of the hold for a held operation):
   `expired` with `hub_unreachable` (the session gets
   `failed`, `retryable:true`; the hub never knew the operation, so no event or transition is written). A final
   refusal of the request (`4xx` other than `429`) ends `failed` (`rights_denied` for `403`, else `upstream_error`).
3. **Decision**: `accepted` -> execute; `duplicate` -> the original's result (below); `denied`/`rejected` -> the
   answer (with the local error and its pointers when the runner or guest rejected it; a `subagent.request` denied
   with `limit_exceeded` gets a sentence with the current subagent limits, `subagents.limits.denied_message`).
4. **Execution** (`_execute`): outbox `operation_transition executing`, then the executor of `EXECUTORS` with
   retries for retryable failures - at most 3 more attempts after 2 s, 8 s, 30 s (at least `retry_after`; a
   `retry_after` above 60 s ends the retries) - then `failed` with `retryable:true`. A retryable failure while the
   GitHub account's quota is used up or held (noted by the client, HOT-52) waits for the noted time and runs again,
   without counting as an attempt, for at most `QUOTA_HOLD_S` together. Non-retryable failures end at
   once; an executor that raises anything else is `upstream_error` (`github.app.NotInstalled`: `repo_not_accessible`
   with the sentence of `ops.not_installed`, not retried). An operation found `executing` when the pipeline
   starts (the daemon stopped during the executor) is taken up again when its type is one of `drain.RESUMABLE`
   (`_resume`: a test run and a subagent's start or instruction outlive the daemon, so an update of the runner, a
   restart by itself and a crash throw none of them away); every other one ends `failed` `timeout`, `retryable:true`:
   it is never executed twice. A type of `INTERRUPTED_ACTIONS` (its request may have changed an outside service,
   ADR-524 section 6) or of `INTERRUPTED_TEXTS` (`mail.send` and `mail.draft`, ADR-904 stage S2a; `telegram.send`, stage
   S2b) ends `timeout` without a retry and says to check that service first. A planned restart avoids that with a drain
   (`drain.py`): while its marker holds, no executor starts - checked in the transaction that would set `executing` -,
   an accepted operation stays `accepted` until the release ends the drain (`drain_held` in the log, once per
   operation); a new test run starts all the same (`drain.UNHELD`).
5. **Result** (`_finish`): in **one** transaction the outbox `event` `operation.result` (encrypted `{operation_id,
   status, connection_of?, dedupe_tag?, result|error}`; `result` is the stored form of `contentfree.result`, without
   file contents - the answer to the session keeps the whole result, owner decision of 2026-12-12; a duplicate on
   another device takes the stored form (no run is handed to another device, ADR-631 addendum of 2026-12-12);
   `connection_of`: for a type that needs a personal connection, the task owner - the only person whose connection
   its checks and executor used or could use, HOT-14, ADR-636; `dedupe_tag`: the tag of the operation's registration
   when it had a dedupe slot), then the `operation_transition` (`succeeded`/`failed` with `result_event_id`), and
   the answer stored with the row; then `POST /v1/pending/{id}/answer`. A result that does not fit into an event (E8)
   ends `failed` `size_exceeded`. A result with `existing:true` (an open pull request found by the executor) is
   answered `status:"duplicate"` without `duplicate_of`.
6. **Duplicates** (`_duplicate`): the original's outcome from its local row or its verified `operation.result` event
   (`results.original_outcome`; while the original is not local each poll asks for its result by name,
   `results.fetch_named`, so it waits for no other event of the inbox), counted only when the
   original carries this operation's dedupe tag (any other original the hub names stays unanswered), polled every second
   within the MCP wait (20 s from the request): `duplicate` with `duplicate_of` and the original's result; an original
   that failed gives `failed` with its error; nothing final in time gives `pending` with `duplicate_of`.
7. **Answer** (`_deliver`): up to 3 attempts (1 s, 2 s); a refusal of the guest (the pending call is unknown or
   answered) ends the attempts. A guest before HOT-33 gets the answer in the form its contracts allow
   (`guest_features.older_answer`: no `fork`, `repo_read_only` named `repo_not_accessible` with the same message).
   If the MCP call had already returned `pending` (19 s or more since the request reached the runner; the guest waits
   20 s), the `operation.finished` notifier (RUN-14, `extensions.finished_notifier`) is
   called for a final answer; without a notifier it is logged. An answer whose guest is gone for good is not tried at
   all and ends at once (`answer_undeliverable operation_id= vm_id= reason=`): the VM is not running (`vm_stopped`,
   `vm_stopping`, `vm_deleted`, ...; its agents ended with it), the session ended (`session_ended`) or moved to
   another VM (`session_moved`) - no agent waits for it there any more. A running VM whose guest stays unreachable
   ends the answer after `ANSWER_GIVE_UP_S` of failed rounds (`answer_abandoned operation_id= vm_id=
   reason=guest_unreachable seconds=`) instead of every scan for `ANSWER_WINDOW_S` (the loop of 2026-12-04), and at
   once when that time would fall beyond the last scan of `ANSWER_WINDOW_S` (the window less `PERIOD_S`), after which
   no scan comes back to the answer. Both
   count as answered; a late final answer still gets its `operation.finished` notice. The notice is sent before the
   answer is marked answered (`answered_at`): a daemon that stops in between delivers the answer again after its start
   and sends the notice again with the same ping ID, so the wake of a waiting main session (`pings.wake`) is not lost.

`answer(operation_id)` and `wait_answer(operation_id, seconds)` give the current MCP outcome of an operation for
`get_operation` (RUN-08).
"""

from __future__ import annotations

import asyncio
import random as _random
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from agent_runner import registry
from agent_runner.contexts import involvement
from agent_runner.contexts import store as context_store
from agent_runner.credentials import acting, identities
from agent_runner.credentials import cache as credential_cache
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import app as github_app
from agent_runner.github import (
    dispatch_facts,
    gitmirror_facts,
    identity,
    label_ci,
    merge_release,
    ops,
    pull_page,
    quota,
    reach,
    ready_target,
    rerun_facts,
    review_once,
    rights,
)
from agent_runner.github.client import GitHubError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.model import orders, policy
from agent_runner.operations import (
    checks,
    child_refusal,
    ci_rerun,
    contentfree,
    creations,
    drain,
    failures,
    pull_note,
    record_fields,
    records,
    register,
    results,
    review_pull,
    review_record,
    rules,
    rules_release,
    test_vm,
)
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import (
    NEEDS_PRECHECK,
    CheckFailed,
    Executor,
    Notify,
    OperationContext,
    OperationFailed,
    Precheck,
    PrecheckRequest,
    PrecheckResult,
    finished_notifier,
    known_code,
    prechecks,
)
from agent_runner.operations.failures import conforming_message, hub_reason
from agent_runner.operations.records import Operation
from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import check as profile_check
from agent_runner.profiles import state as profile_state
from agent_runner.sessions import records as session_records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.events import session_event
from agent_runner.sessions.moving import MOVING, moves_of, session_moving
from agent_runner.sessions.records import LocalSession
from agent_runner.store.pool import reader
from agent_runner.subagents import guest_features
from agent_runner.subagents import limits as subagent_limits
from agent_runner.subagents import remote as subagent_remote
from agent_runner.subagents import store as subagent_store
from agent_runner.sync.http import HubClient
from agent_runner.sync.outbox import event_draft
from agent_runner.sync.seal import Sealer, check_draft
from agent_runner.vm import records as vm_records


def _handed(op: Operation) -> bool:
    """The operation carries a mark of the withdrawn handover (`HANDED_MARKS`)."""
    checked = op.checked or {}
    return any(mark in checked for mark in HANDED_MARKS)


def _interrupted(op_type: str) -> OperationFailed:
    """The failure of an operation found `executing` after the daemon stopped whose type is not taken up again
    (`drain.RESUMABLE`; module docstring, step 4)."""
    action = INTERRUPTED_ACTIONS.get(op_type)
    if action is not None:
        return OperationFailed("timeout", message=INTERRUPTED.format(action=action))
    if op_type in INTERRUPTED_TEXTS:
        return OperationFailed("timeout", message=INTERRUPTED_TEXTS[op_type])
    return OperationFailed("timeout", retryable=True)


def _connection_of(op: Operation) -> dict[str, str]:
    """`connection_of` of the result event (HOT-14, ADR-636): the task owner of a type that needs a personal
    connection - the only person whose connection its pre-checks and executor used or could use; nothing otherwise."""
    user = acting.identity_user(op)
    if user is None or acting.needs(op.type) is None:
        return {}
    return {"connection_of": user}


def _answered(op: Operation, decision: register.Decision) -> dict[str, Any]:
    """What of an accepted answer the pipeline keeps with the checks for the executor: the hub's answer of a
    `milestone.*` (ADR-1049 section 8, the executor returns it), its merge request of a `github.merge` (ADR-1905, the
    executor returns it), its booking order of a dedicated Mac (ADR-1106) and the
    tag of the task's pull request it matched for a `github.workflow_dispatch` (ADR-1259 section 3); the executor
    carries each out. Of a `review.verdict` whether the hub stored its review record (check H3f), which the verdict's
    result names; of an update with `notice` the reason the hub kept no notice record (check H3h), which its result
    names; of a `github.comment` the hub's answer to its release record, by which the executor posts the comment or
    not. Of a type that reads whole commits the ticket of the Git mirror (ADR-4717)."""
    kept: dict[str, Any] = {}
    if decision.milestone is not None:
        kept[register.MILESTONE_ANSWER] = decision.milestone
    if decision.todo is not None:
        kept[register.TODO_ANSWER] = decision.todo  # a to-do type's answer, or the refusal of a `task.complete`
    if decision.capture is not None and op.type == register.TASK_CAPTURE:
        kept[register.CAPTURE_ANSWER] = decision.capture  # ADR-2778: the executor returns it
    if decision.note is not None and op.type in pull_note.TYPES:
        kept[pull_note.ANSWER] = decision.note  # ADR-2925: the executor returns it, a list with the opened texts
    if decision.ci_start is not None and op.type == ci_rerun.TYPE:
        kept[ci_rerun.ANSWER] = decision.ci_start  # ADR-889: the executor returns it, or fails with its error
    if decision.rules_release is not None and op.type == rules_release.TYPE:
        kept[rules_release.ANSWER] = decision.rules_release  # ADR-4767: as the answer of `ci.rerun`
    if decision.merge_request is not None and op.type == merge_release.TYPE:
        kept[merge_release.ANSWER] = decision.merge_request  # ADR-1905: the executor returns it
    if decision.mac_booking is not None and op.type in register.MAC_TYPES:
        kept[register.MAC_BOOKING] = decision.mac_booking
    if decision.dispatch_pull is not None and op.type == dispatch_facts.TYPE:
        kept[dispatch_facts.DATA] = decision.dispatch_pull
    if decision.ready_target and op.type == ready_target.TYPE:
        kept[ready_target.DATA] = True  # the hub marks the draft ready itself (WP-29b of ADR-1932)
    if decision.pull_page is not None and op.type in pull_page.TYPES:
        kept[pull_page.DATA] = decision.pull_page  # PR-2279: the executor puts the page address first in the text
    if decision.git_mirror is not None and op.type in gitmirror_facts.TYPES:
        kept[gitmirror_facts.DATA] = decision.git_mirror  # ADR-4717: the executor reads the commits there first
    # H3f, H3g, H3h: what the hub answered to the record of the registration, by its kind; the result names it
    kept.update(record_fields.kept(op.type, decision))
    return kept


ATTRIBUTE = "operation_pipeline"
TASK_COMMIT_TYPES = {"github.push": "commit_sha", "github.rebase": "expected_sha"}
"""Types whose formal checks need the commits the task created (`results.own_commits`), with the parameter naming the
commit the check looks up."""
INTERRUPTED_ACTIONS = {"cloudflare.pages_deploy": "deploy", "cloudflare.pages_rollback": "roll back"}
"""Types whose executor may have changed an outside service before the daemon stopped (ADR-524 section 6), with the
action named in `INTERRUPTED`: found `executing`, they end `timeout` without a retry, since a repetition could deploy
twice."""
INTERRUPTED = (
    "The runner stopped while this operation ran; Cloudflare may have carried out the request to {action}. Check the"
    " project's deployments before you {action} again."
)
INTERRUPTED_TEXTS = {
    "mail.send": "The runner stopped while this operation ran: the mail may have been sent, or it was still held for"
    " the owner's confirmation and nothing was sent. Check the mailbox's sent folder (mail.find) before you send it"
    " again.",
    "mail.draft": "The runner stopped while this operation ran; the draft may have been stored. Check the mailbox's"
    " drafts with its owner before you draft it again.",
    "telegram.send": "The runner stopped while this operation ran: the message may have been sent, or it was still held"
    " for the owner's confirmation and nothing was sent. Read the chat (telegram.find) before you send it again.",
}
"""Further types whose executor may have changed an outside service (ADR-904 stage S2a: a mail sent or a draft stored
twice; stage S2b: a Telegram message sent twice), each with its own sentence: found `executing`, they end `timeout`
without a retry like `INTERRUPTED_ACTIONS`."""
MCP_WAIT_S = 20.0
PENDING_AFTER_S = 19.0
EXPIRY_S = 600.0
RETRY_DELAYS = (2.0, 8.0, 30.0)
RETRY_AFTER_MAX_S = 60.0
PERIOD_S = 5.0
KEY_WAIT_S = 2.0
DUPLICATE_POLL_S = 1.0
HANDED_MARKS = ("handed_to", "handed_in")
"""The marks a runner before the ADR-631 addendum of 2026-12-12 stored with a `test.run` it handed to another device
(`handed_to`) or took from one (`handed_in`): such an operation found after the update ends visibly (`_withdrawn`)."""
WITHDRAWN = (
    "The handover of test runs to another device was withdrawn: the hub stores no copy of a workspace (ADR-631,"
    " addendum of 2026-12-12). Start the run again."
)
ANSWER_ATTEMPTS = 3
ANSWER_BACKOFF_S = 1.0
ANSWER_WINDOW_S = 900.0
ANSWER_GIVE_UP_S = 120.0
"""How long an answer is tried against a running VM whose guest does not answer before it is abandoned (`_deliver`):
long enough for a short hang of the guest's control process, short of the loop of `ANSWER_WINDOW_S`."""
ACCEPTED_EXPIRY_S = 1740.0
"""The hub expires an operation 30 min in `accepted` without `executing` (03 §12); acceptance is never earlier than
the request, nor than the end of its hold, so an operation whose request - or, after a hold, whose hold's end - is older
than this (with a minute of margin) is not executed any more (`_accepted_age`)."""
STORE_ATTEMPTS = 3
HOLD_S = 900.0
"""A held operation waits at most 15 min from its request (KOR-25)."""
HOLD_MAX = 3
"""Held operations per session at a time."""
WAITING_EVERY_S = 60.0
"""At most one `waiting` event per session and reason within this time."""
HOLD_CODES = {"github_not_connected": "github_connection", "repo_not_accessible": "github_access"}
"""Check error code -> waiting reason of a held operation (`github_access`: KOR-65, rule E-29)."""
QUOTA_REASON = "github_quota"
QUOTA_HOLD_S = 7200.0
"""An operation waits at most this long for GitHub's quota (HOT-52): two of GitHub's hourly windows."""
QUOTA_MARGIN_S = 2.0
"""Seconds after the quota's reset before the step runs again."""
QUOTA_MIN_WAIT_S = 10.0
"""The shortest wait of an executor for the quota (a reset GitHub named in the past never makes a busy loop)."""
QUOTA_MESSAGE = "The GitHub account's request quota is used up; the operation waits for its reset."
QUOTA_TIMEOUT = "The GitHub account's request quota stayed used up for two hours."
UNAVAILABLE_REASON = "github_unavailable"
UNAVAILABLE_RECHECK_S = 30.0
"""An operation whose pre-check found GitHub unreachable or failing is checked again after this long (HOT-52)."""
UNAVAILABLE_MESSAGE = "GitHub did not answer properly; the operation waits and is checked again."
UNAVAILABLE_TIMEOUT = "GitHub did not answer properly within 15 minutes."
TRANSIENT_CODES = frozenset({"upstream_error"})
"""Codes of a failed pre-check that a GitHub failure of the moment may have caused (`quota.Note.transient`)."""
GITHUB_WAITS = frozenset({QUOTA_REASON, UNAVAILABLE_REASON})
"""Waiting reasons nobody is asked to act on: no `waiting` event, no `HOLD_MAX`; the operation goes on by itself."""
WAITING_TEXTS = {
    QUOTA_REASON: "Waiting for GitHub quota: the GitHub account's request quota is low or used up. The platform checks"
    " again at {time} UTC and continues this operation by itself. GitHub is not broken: do not request the operation"
    " again; read its result with get_operation or wait for the notice that it finished.",
    UNAVAILABLE_REASON: "Waiting for GitHub: GitHub did not answer properly. The platform checks again at {time} UTC"
    " and continues this operation by itself. Do not request it again; read its result with get_operation or wait"
    " for the notice that it finished.",
}
"""The platform's sentence of `waiting.message` in a `pending` answer (HOT-52); `{time}` is `HH:MM:SS`."""
VM_ROOM_TEXT = (
    "{said} The platform asks again by itself and ends the wait at {time} UTC at the latest when no room came free;"
    " an update of the platform meanwhile moves that time. Do not request the operation again; read its"
    " result with get_operation or wait for the notice that it finished."
)
"""`waiting.message` of an operation whose VM waits for room: `{said}` is the hub's sentence with the figures,
`{time}` this device's own bound, which counts anew from the last answer of a rollout; the hub ends a wait for disk or
without an eligible device earlier (`agent_hub.capacity.starts.BACKSTOP`)."""
SUBAGENT_START_TEXT = (
    "{said} The platform looks again by itself. Do not request the subagent again; read the result of this operation"
    " with get_operation or wait for the notice that it finished."
)
"""`waiting.message` of a `subagent.request` whose child does not run yet: `{said}` is the sentence of
`subagents.retries.cause_of`."""
GITHUB_WAIT_API = 3
"""`model_fallback.api` of a hub that takes `cause` in the item `session_wait` (the GitHub quota wait, HOT-52)."""
TIMEOUT_MESSAGES = {
    "github_connection": "The task owner did not connect GitHub within 15 minutes.",
    "github_access": "The owner of the task's GitHub identity did not give the GitHub connection access to the"
    " repository within 15 minutes.",
}
FULL_MESSAGES = {
    "github_connection": "The task owner is already being asked to connect GitHub. Wait for the pending GitHub"
    " operations of this session before you request more.",
    "github_access": "The owner of the task's GitHub identity is already being asked to give GitHub access. Wait for"
    " the pending GitHub operations of this session before you request more.",
}
"""The answer to an operation beyond `HOLD_MAX` (a fixed platform text)."""
ACCESS_RECHECK_S = 30.0
"""An operation held for repository access asks GitHub again at most this often while the task owner's credential
is unchanged (an installation, an organisation's approval or an SSO authorisation changes nothing the runner sees)."""
NOT_CONNECTED_MESSAGE = checks.NOT_CONNECTED
SESSION_ENDED = frozenset({"stopping", "stopped", "failed"})
"""Session states in which a held operation is not run any more (a closed task stops its sessions)."""
SESSION_ENDED_MESSAGE = "The session ended while the operation waited for a GitHub connection."
HOLD_LATE = "late"
HOLD_FULL = "full"
ERROR_KEYS = frozenset({"code", "message", "pointers", "retryable"})

PRECHECK_FAILED = "A pre-check of the operation failed"


def _detail(exc: BaseException) -> str:
    """` kind=<kind> status=<n>` of a GitHub failure for the log line, else nothing."""
    if not isinstance(exc, GitHubError):
        return ""
    return f" kind={exc.kind}" + ("" if exc.status is None else f" status={exc.status}")


def precheck_message(exc: BaseException) -> str:
    """The answer to a pre-check that failed with anything but `CheckFailed` (HOT-52): what failed, from the
    platform's own closed vocabulary - a GitHub answer's kind and HTTP status, else the error's class - so the agent
    can tell a GitHub refusal from a failure of the platform and request the operation again (never GitHub's or a
    session's text)."""
    if isinstance(exc, GitHubError):
        status = "" if exc.status is None else f", HTTP {exc.status}"
        return (
            f"{PRECHECK_FAILED}: GitHub answered {exc.kind}{status} to a request of the check. Request the operation"
            " again; if it fails the same way, report it."
        )
    return (
        f"{PRECHECK_FAILED} on the platform ({type(exc).__name__}). Request the operation again; if it fails the same"
        " way, report it."
    )


def clean_error(error: Mapping[str, Any], *, refused: bool = True) -> dict[str, Any]:
    """The members of an operation error object that the contract allows (`ops/objects.json#/$defs/error`), always with
    a message: one outside the contract is made conforming, a missing one names the code (`conforming_message`;
    `refused` false for the error of an operation that failed)."""
    code = known_code(error.get("code"))
    out: dict[str, Any] = {"code": code, "message": conforming_message(error.get("message"), code, refused=refused)}
    pointers, retryable = error.get("pointers"), error.get("retryable")
    out.update(failures.contract_pointers(pointers))
    if isinstance(retryable, bool):
        out["retryable"] = retryable
    return out


def _review_shape(op_type: str, code: str, data: Mapping[str, Any]) -> str | None:
    """The reason of the hub's `params_invalid` for a `github.comment` whose registration named the facts of the
    pre-check (`review_once.DATA`): the merge signal of its block in the shape of the hub's switch `finding_classes`,
    as the newest device state names it (`review_once.held`, as the device's guard reads it), never an outdated runner
    (`failures.review_shape_reason`, the production incident of 2026-12-24, ADR-2294). None for every other refusal and
    for a registration without facts, whose reason stays that of the code (`failures.hub_reason`)."""
    if code != "params_invalid" or op_type != review_once.COMMENT:
        return None
    return failures.review_shape_reason(op_type, data.get(review_once.DATA), review_once.held())


class Pipeline:
    def __init__(
        self,
        env: SessionEnv,
        *,
        client: HubClient,
        sealer: Sealer,
        executors: Mapping[str, Executor],
        prechecks: Mapping[str, Precheck] | None = None,
        notify: Notify | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random: Callable[[], float] = _random.random,
    ) -> None:
        self.env = env
        self.sealer = sealer
        self.executors = dict(executors)
        self.prechecks = dict(prechecks or {})
        self._access_checked: dict[str, float] = {}
        """Monotonic time of the last check of each operation held for repository access (`_access_wait`)."""
        self._quota_until: dict[str, tuple[str, float, str]] = {}
        """Operation ID -> (reason, wall-clock time it goes on, session ID) of each operation that waits for GitHub
        (HOT-52): held for GitHub's quota or for GitHub that did not answer, or an executor waiting for the quota."""
        self._told: set[str] = set()
        """Operations whose MCP call got the `pending` answer with `waiting` (`_tell_waiting`): the final answer comes
        with `operation.finished`."""
        self._vm_waits: dict[str, tuple[str, float]] = {}
        """Operation ID -> (the hub's sentence, wall-clock time the wait ends) of each operation whose VM waits for
        room now (`vm_wait`)."""
        self._start_waits: dict[str, tuple[str, float]] = {}
        """Operation ID -> (why it waits, seconds until the next look) of each `subagent.request` whose child does not
        run yet (`start_wait`)."""
        self._telling: set[asyncio.Task[None]] = set()
        """The early answers of `vm_wait` on their way (kept until they end)."""
        self._reported: dict[str, float] = {}
        """Session ID -> the GitHub quota wait last reported to the hub (`_report_wait`)."""
        self.notify = notify
        self.sleep = sleep
        self.registrar = register.Registrar(client, clock=env.clock, sleep=sleep, random=random, log=env.log)
        self.client = client
        """The hub, also for its list of core repositories at the end of a write (`involvement.core_known`)."""
        self.trigger = asyncio.Event()
        self.running: dict[str, asyncio.Task[None]] = {}
        self.finished: set[str] = set()
        """Operations whose `operation.finished` notifier ran in this daemon (at most once each)."""
        self.picked: dict[str, tuple[float, float]] = {}
        """operation ID -> (pipeline clock when picked up, seconds since the request at that time)."""
        self.drain_held: set[str] = set()
        """Accepted operations a drain kept from their executor in this daemon (logged once each, `_execute`)."""
        self.unanswered: dict[str, float] = {}
        """operation ID -> pipeline clock of its first delivery round that failed (`_deliver`, `ANSWER_GIVE_UP_S`)."""

    # -- small helpers -------------------------------------------------------------------------------------------

    def wake(self) -> None:
        self.trigger.set()

    def now(self) -> datetime:
        return datetime.fromtimestamp(self.env.wall(), UTC)

    def line(self, text: str) -> None:
        self.env.log(f"runner.operations {text}")

    def elapsed(self, op: Operation) -> float:
        """Seconds since the request: the larger of the store age of the row and the guest's `requested_at` at
        pick-up (a runner that lagged behind the journal or restarted), then the pipeline clock."""
        if op.id not in self.picked:
            lag = max(op.age, self._since_request(op.requested_at), 0.0)
            self.picked[op.id] = (self.env.clock(), lag)
        started, lag = self.picked[op.id]
        return lag + self.env.clock() - started

    def _since_request(self, requested_at: str) -> float:
        """Seconds since the guest's `requested_at` (device wall clock), 0 when it is not a contract time."""
        try:
            at = datetime.strptime(requested_at, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
        except ValueError:
            return 0.0
        return self.env.wall() - at.timestamp()

    async def load(self, operation_id: str) -> Operation | None:
        async with store_session(self.env.db) as conn:
            return await records.get(conn, operation_id)

    async def _reload(self, operation_id: str) -> Operation:
        found = await self.load(operation_id)
        assert found is not None
        return found

    async def _session(self, op: Operation) -> LocalSession | None:
        async with store_session(self.env.db) as conn:
            return await session_records.get(conn, op.session_id)

    def enabled(self, op_type: str) -> bool:
        return op_type in self.executors and (op_type not in NEEDS_PRECHECK or op_type in self.prechecks)

    # -- the loop ------------------------------------------------------------------------------------------------

    async def scan(self) -> list[str]:
        """Start a task for every operation with work left that is not being worked on; returns the started IDs."""
        async with store_session(self.env.db) as conn:
            found = await records.pending_work(conn, ANSWER_WINDOW_S)
        started = [operation_id for operation_id in found if operation_id not in self.running]
        for operation_id in started:
            self.running[operation_id] = asyncio.ensure_future(self._run(operation_id))
        return started

    async def _run(self, operation_id: str) -> None:
        try:
            await self.process(operation_id)
        except Exception as exc:
            self.line(f"process_failed operation_id={operation_id} error={type(exc).__name__}")
        finally:
            self.running.pop(operation_id, None)
            self.picked.pop(operation_id, None)

    async def settle(self) -> None:
        """Wait until every running operation task ended (tests, shutdown)."""
        while self.running:
            await asyncio.gather(*list(self.running.values()), return_exceptions=True)

    async def wait(self, seconds: float, stopping: asyncio.Event) -> None:
        waiters = {
            asyncio.ensure_future(self.trigger.wait()),
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(self.sleep(seconds)),
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)

    async def loop(self, stopping: asyncio.Event) -> None:
        """Scan on every wake-up and every `PERIOD_S` until `stopping`; a failed scan is logged and repeated."""
        try:
            while not stopping.is_set():
                self.trigger.clear()
                try:
                    await self.scan()
                except Exception as exc:
                    self.line(f"scan_failed error={type(exc).__name__}")
                await self.wait(PERIOD_S, stopping)
        finally:
            for task in list(self.running.values()):
                task.cancel()
            await asyncio.gather(*list(self.running.values()), return_exceptions=True)

    # -- one operation -------------------------------------------------------------------------------------------

    async def process(self, operation_id: str) -> None:
        op = await self.load(operation_id)
        if op is None:
            return
        self.elapsed(op)
        if op.state == "received" and op.registration is None and await self._moved(op):
            moves_of(self.env.context).refuse(op.id)  # also one recorded before the gate closed: a cut ignores it
            op = await self._moving(op)
        if op.state == "received":
            op = await self._register(op)
        if op.state in ("accepted", "executing") and _handed(op):
            op = await self._withdrawn(op)
        elif op.state == "accepted" and self._accepted_age(op) >= ACCEPTED_EXPIRY_S:
            op = await self._expire(op, "timeout")
        elif op.state == "accepted":
            op = await self._execute(op)
        elif op.state == "executing" and op.type in drain.RESUMABLE:
            op = await self._resume(op)
        elif op.state == "executing":
            op = await self._finish(op, failure=_interrupted(op.type))
        if op.state == "duplicate" and op.answer is None:
            op = await self._duplicate(op)
        if op.answer is not None and op.answered_at is None and "handed_in" in (op.checked or {}):
            async with self.env.transaction() as conn:  # no session of this device waits for it (`_withdrawn`)
                await records.update(conn, op.id, answered_at=self.now())
        elif op.answer is not None and op.answered_at is None:
            await self._deliver(op)

    # -- checks and registration ---------------------------------------------------------------------------------

    async def _check(self, op: Operation, session: LocalSession) -> dict[str, Any]:
        env = self.env
        async with store_session(env.db) as conn:
            current = await workgroup_settings.load(conn, env.storage_key, op.wg_id)
            connected = await identity.available(conn, op, session)
        field = TASK_COMMIT_TYPES.get(op.type)
        needed = None if field is None else op.params.get(field)
        commits: set[str] = set()
        if isinstance(needed, str):  # the commit the formal check looks up (a rebase without `expected_sha`: none)
            commits = await results.own_commits(
                env.context, env.db, op.task_id, wg_id=op.wg_id, storage_key=env.storage_key, needed=needed
            )
        request = checks.CheckRequest(
            op_type=op.type,
            params=op.params,
            settings=current,
            connected=connected,
            task_commits=frozenset(commits),
        )
        params = checks.check(request)
        profiled = await profile_check.operation(env.db, op, session)
        if not self.enabled(op.type):
            raise CheckFailed("unknown_type", message="The operation type is not enabled on this device.")
        precheck = self.prechecks.get(op.type)
        found = PrecheckResult()
        if precheck is not None:
            try:
                found = await precheck(PrecheckRequest(env.context, op, session, current, params))
            except CheckFailed:
                raise
            except github_app.NotInstalled as missing:  # the company account's App does not reach the repository
                raise ops.not_installed(env.context, missing) from None
            except Exception as exc:
                self.line(f"precheck_failed operation_id={op.id} error={type(exc).__name__}{_detail(exc)}")
                raise CheckFailed("upstream_error", message=precheck_message(exc)) from None
        if any(name not in found.dedupe for name in NEEDS_PRECHECK.get(op.type, ())):
            raise CheckFailed("unknown_type", message="The operation type is not enabled on this device.")
        noted = await register.attribution(env.context, session, op, params)
        asked = {**self._child_model(op, params), **self._child_compaction(op, params)}
        return {"params": params, "dedupe": dict(found.dedupe), "data": {**profiled, **noted, **asked, **found.data}}

    async def _checks(self, op: Operation) -> tuple[Operation, dict[str, Any] | None, dict[str, Any]] | None:
        """The (reloaded) operation, the local error and the checked parameters; None while the operation is held."""
        error = op.local_error
        checked: dict[str, Any] = {}
        step: dict[str, Any] | None = None
        session = await self._session(op)
        if error is None and session is None:
            error = CheckFailed("not_found", message="The session is not known on this device.").error()
            # its session is gone: it waits for GitHub no more (`_quota_until`), and the hub learns the session's wait
            if self._quota_until.pop(op.id, None) is not None or op.session_id in self._reported:
                await self._report_wait(op.session_id)
        if error is None:
            assert session is not None
            version = await self._github_version(op)
            ended = op.held and session.state in SESSION_ENDED
            if acting.needs(op.type) is not None and acting.identity_user(op) is None:
                # the session names no task owner: no identity to act with, never held (ADR-628)
                self.line(f"no_task_owner operation_id={op.id} session_id={session.id}")
                error = CheckFailed("identity_forbidden", message=acting.OWNER_UNKNOWN).error()
            elif ended or (
                op.held_reason == "github_connection"
                and op.held
                and version is not None
                and version == op.held_credential
            ):
                # an ended session's operation is released below; the same credential was refused before: no new
                # request with it until another one arrives
                error = CheckFailed("github_not_connected", message=NOT_CONNECTED_MESSAGE).error()
            elif self._access_wait(op, version):
                step = op.held_next
                assert step is not None
                error = {"code": "repo_not_accessible", "message": reach.message(step, str(op.params.get("repo")))}
            elif self._quota_wait(op):
                error = {"code": "upstream_error", "message": self._wait_message(op.id)}
            else:
                checked, error, step = await self._noted_check(op, session)
            held = await self._hold(op, session, error, version, step)
            if held is None:
                if op.id in self._quota_until:
                    await self._report_wait(op.session_id)
                    await self._tell_waiting(op)
                return None
            self._access_checked.pop(op.id, None)
            if self._quota_until.pop(op.id, None) is not None or op.session_id in self._reported:
                await self._report_wait(op.session_id)
            op, error = held
        return op, error, checked

    async def _noted_check(
        self, op: Operation, session: LocalSession
    ) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
        """`_check` with a fresh quota note: the checked parameters, the error and the next step. A failure while
        GitHub's quota is used up, or after GitHub did not answer properly, marks the operation as waiting for GitHub
        (`_quota_until`, HOT-52)."""
        self._quota_until.pop(op.id, None)
        checked: dict[str, Any] = {}
        error: dict[str, Any] | None = None
        step: dict[str, Any] | None = None
        note = quota.Note()
        tokens = quota.NOTE.set(note), quota.CALLER.set((op.type, op.session_id))
        try:
            checked = await self._check(op, session)
        except CheckFailed as failed:
            error, step = failed.error(), failed.next_step
            if isinstance(failed.__context__, GitHubError):  # what GitHub answered; the refusal names only its code
                self.line(ops.precheck_refused(op.id, op.type, str(error.get("code")), failed.__context__))
            if note.seconds is not None:
                resume = self.env.wall() + note.seconds + QUOTA_MARGIN_S
                self._quota_until[op.id] = (QUOTA_REASON, resume, op.session_id)
                error = {"code": "upstream_error", "message": QUOTA_MESSAGE}
            elif note.transient and error.get("code") in TRANSIENT_CODES:
                # GitHub failed for a moment (after a quota's reset every waiting step asks at once): held and checked
                # again, never rejected for it (HOT-52)
                resume = self.env.wall() + UNAVAILABLE_RECHECK_S
                self._quota_until[op.id] = (UNAVAILABLE_REASON, resume, op.session_id)
                error = {"code": "upstream_error", "message": UNAVAILABLE_MESSAGE}
        finally:
            quota.NOTE.reset(tokens[0])
            quota.CALLER.reset(tokens[1])
        self._access_checked[op.id] = self.env.clock()
        return checked, error, step

    # -- held operations (KOR-25) --------------------------------------------------------------------------------

    def _accepted_age(self, op: Operation) -> float:
        """Seconds counted against `ACCEPTED_EXPIRY_S`: since the request, or since the end of a hold (ADR-798: an
        operation held for GitHub's quota for more than 29 min was registered at the reset and then expired at once
        as `timeout` - 2026-12-07, 21:56 UTC - although the hub's 30 min count from its decision, after the hold)."""
        if op.held_ended_at is None:
            return op.age
        return max(0.0, self.env.wall() - op.held_ended_at.timestamp())

    def _since_start(self, op: Operation) -> float:
        """Seconds counted against the registration expiry: since the request, or since the end of a hold."""
        if op.held_ended_at is None:
            return self.elapsed(op)
        return max(0.0, self.env.wall() - op.held_ended_at.timestamp())

    def _access_wait(self, op: Operation, version: int | None) -> bool:
        """Whether an operation held for repository access keeps waiting without a new request to GitHub: the acting
        user's credential is the one checked last and the last check is younger than `ACCESS_RECHECK_S`."""
        if not op.held or op.held_reason != "github_access" or op.held_next is None or version != op.held_credential:
            return False
        last = self._access_checked.get(op.id)
        return last is not None and self.env.clock() - last < ACCESS_RECHECK_S

    def _quota_wait(self, op: Operation) -> bool:
        """Whether an operation held for GitHub keeps waiting without a new check: the quota's reset (with
        `QUOTA_MARGIN_S`) or the next check of GitHub that did not answer (`UNAVAILABLE_RECHECK_S`) has not come yet."""
        found = self._quota_until.get(op.id)
        held = op.held and op.held_reason in GITHUB_WAITS
        return held and found is not None and found[0] == op.held_reason and self.env.wall() < found[1]

    def _wait_message(self, operation_id: str) -> str:
        found = self._quota_until.get(operation_id)
        return UNAVAILABLE_MESSAGE if found is not None and found[0] == UNAVAILABLE_REASON else QUOTA_MESSAGE

    def _hold_reason(self, op: Operation, error: dict[str, Any] | None) -> str | None:
        """The waiting reason of a failed check: GitHub's quota when the client noted it, GitHub that did not answer
        (`github_unavailable`), else the reason of the error's code for an operation of a task with a known owner
        (`HOLD_CODES`; the owner is asked); None: not held."""
        found = self._quota_until.get(op.id)
        if error is not None and found is not None:
            return found[0]
        if acting.needs(op.type) is None or acting.identity_user(op) is None:
            return None
        return HOLD_CODES.get(str((error or {}).get("code")))

    async def _github_version(self, op: Operation) -> int | None:
        async with store_session(self.env.db) as conn:
            return await identities.generation(conn)

    async def _hold(
        self,
        op: Operation,
        session: LocalSession,
        error: dict[str, Any] | None,
        version: int | None,
        step: dict[str, Any] | None = None,
    ) -> tuple[Operation, dict[str, Any] | None] | None:
        """Hold, keep holding (None) or release the operation after its checks (module docstring, step 1a)."""
        reason = self._hold_reason(op, error)
        now = self.now()
        if op.held and session.state in SESSION_ENDED:
            self.line(f"hold_session_ended operation_id={op.id} session_state={session.state}")
            return await self._end_hold(op, now), {"code": "not_found", "message": SESSION_ENDED_MESSAGE}
        if reason == "github_access" and step is None:
            reason = None  # an access refusal without a next step is never held (none is built without one)
        if reason is not None and op.held_until is not None and now >= op.held_until:
            assert error is not None
            text = (
                QUOTA_TIMEOUT
                if reason == QUOTA_REASON
                else UNAVAILABLE_TIMEOUT
                if reason == UNAVAILABLE_REASON
                else TIMEOUT_MESSAGES[reason]
            )
            if reason == "github_access" and error.get("message"):
                text = f"{text} {error['message']}"[:1024]
            error = {"code": error["code"], "message": text}
            self.line(f"hold_timeout operation_id={op.id} reason={reason}")
            return await self._end_hold(op, now), error
        if reason is None or op.held_ended_at is not None:
            return (await self._end_hold(op, now) if op.held else op), error
        if op.held_until is None:
            refused = await self._start_hold(op, session, (reason, step), now, version)
            if refused == HOLD_FULL:
                assert error is not None
                return op, {"code": error["code"], "message": FULL_MESSAGES[reason]}
            if refused is not None:
                return op, error
        elif op.held_reason != reason or op.held_next != step:
            # another reason or another step: announced again (the flood limit per reason still applies); a wait for
            # GitHub's quota gets the longer limit of its reason
            extra: dict[str, Any] = {}
            if reason == QUOTA_REASON:
                assert op.held_until is not None
                start = datetime.fromtimestamp(self.env.wall() - self.elapsed(op), UTC)
                extra["held_until"] = max(op.held_until, start + timedelta(seconds=QUOTA_HOLD_S))
            async with self.env.transaction() as conn:
                await records.update(
                    conn,
                    op.id,
                    held_reason=reason,
                    held_next=step,
                    held_credential=version,
                    held_notified_at=None,
                    **extra,
                )
            self.line(f"hold_changed operation_id={op.id} reason={reason}")
        elif op.held_credential != version:
            async with self.env.transaction() as conn:
                await records.update(conn, op.id, held_credential=version)
        if reason not in GITHUB_WAITS:  # nobody is asked to do anything for GitHub's quota or a GitHub failure
            await self._waiting(op.id, session, reason, now)
        return None

    async def _end_hold(self, op: Operation, now: datetime) -> Operation:
        self._access_checked.pop(op.id, None)
        async with self.env.transaction() as conn:
            await records.update(conn, op.id, held_ended_at=now)
        self.line(f"hold_ended operation_id={op.id}")
        return await self._reload(op.id)

    async def _start_hold(
        self,
        op: Operation,
        session: LocalSession,
        why: tuple[str, dict[str, Any] | None],
        now: datetime,
        version: int | None,
    ) -> str | None:
        """Mark the operation held (None), or why not: `HOLD_LATE` (the request is older than `HOLD_S`, a daemon that
        was down; rejected as before) or `HOLD_FULL` (the session holds `HOLD_MAX` already); `why` is the reason and
        the next step of `github_access`."""
        reason, step = why
        repo = op.params.get("repo")
        limit = QUOTA_HOLD_S if reason == QUOTA_REASON else HOLD_S
        until = datetime.fromtimestamp(self.env.wall() - self.elapsed(op), UTC) + timedelta(seconds=limit)
        async with self.env.transaction() as conn:
            await records.lock_session(conn, session.id)
            refused = (
                HOLD_LATE
                if until <= now
                else HOLD_FULL
                if reason not in GITHUB_WAITS and await records.held_count(conn, session.id) >= HOLD_MAX
                else None
            )
            if refused is not None:
                self.line(f"hold_refused operation_id={op.id} reason={reason} why={refused}")
                return refused
            await records.update(
                conn,
                op.id,
                held_reason=reason,
                held_repo=repo if rules.repo_valid(repo) else None,
                held_until=until,
                held_credential=version,
                held_next=step,
            )
        self.line(f"held operation_id={op.id} reason={reason}")
        return None

    async def _waiting(self, operation_id: str, session: LocalSession, reason: str, now: datetime) -> None:
        """The `session.status` `waiting` event of a held operation, once, within the session's rate limit."""
        async with self.env.transaction() as conn:
            await records.lock_session(conn, session.id)
            op = await records.get(conn, operation_id)
            assert op is not None
            assert op.held_until is not None
            last = await records.last_waiting(conn, session.id, reason)
            recent = last is not None and now < last + timedelta(seconds=WAITING_EVERY_S)
            if op.held_notified_at is not None or recent:
                return
            body: dict[str, Any] = {
                "state": "waiting",
                "waiting_for": reason,
                "operation_id": op.id,
                "operation_type": op.type,
            }
            if op.held_repo is not None:
                body["repo"] = op.held_repo
            owner = acting.identity_user(op)  # the person who can connect or release: the task owner (ADR-636)
            assert owner is not None  # an operation without one is never held (`_hold_reason`)
            body["for_user"] = owner
            if op.held_next is not None:
                body["next"] = op.held_next
            body["until"] = session_records.time_text(op.held_until.timestamp())
            await session_event(conn, self.env.outbox, session, kind="session.status", body=body, ts=self.env.at())
            await records.update(conn, op.id, held_notified_at=now)
        self.line(f"waiting operation_id={op.id} reason={reason}")

    # -- waiting for GitHub (HOT-52) -----------------------------------------------------------------------------

    def waiting_of(self, op: Operation) -> dict[str, Any] | None:
        """`waiting` of a `pending` answer: why the operation waits for GitHub and when the platform checks it again,
        to go on by itself or hold it again (the platform's sentence only), why its VM waits for room (`vm_wait`), or
        why the subagent it asked for does not run yet (`start_wait`); None when it waits for none of them."""
        start = self._start_waits.get(op.id)
        if start is not None and op.state == "executing":
            said, seconds = start
            return {
                "reason": guest_features.SUBAGENT_START,
                "until": session_records.time_text(self.env.wall() + seconds),
                "message": SUBAGENT_START_TEXT.format(said=said),
            }
        room = self._vm_waits.get(op.id)
        if room is not None and op.state == "executing":
            said, end = room
            clock = datetime.fromtimestamp(end, UTC).strftime("%H:%M:%S")
            message = VM_ROOM_TEXT.format(said=said, time=clock)
            return {"reason": guest_features.VM_ROOM, "until": session_records.time_text(end), "message": message}
        found = self._quota_until.get(op.id)
        if found is None or op.state not in ("received", "executing"):
            return None
        reason, resume, _session = found
        until = max(resume, self.env.wall())
        clock = datetime.fromtimestamp(until, UTC).strftime("%H:%M:%S")
        return {
            "reason": reason,
            "until": session_records.time_text(until),
            "message": WAITING_TEXTS[reason].format(time=clock),
        }

    async def _tell_waiting(self, op: Operation) -> None:
        """Answer the session's MCP call at once with `pending` and `waiting` (a guest that knows `waiting`, a call
        that is still open): the agent learns why the operation waits and when it is checked again instead of a bare
        `pending` after 20 s. The final answer then comes with `operation.finished` (`_deliver`)."""
        if op.id in self._told or self.elapsed(op) >= PENDING_AFTER_S:
            return
        asked = self.waiting_of(op)
        row = await vm_records.get(self.env.db, op.vm_id)
        if asked is None or row is None:
            return
        room = asked["reason"] == guest_features.VM_ROOM
        known = guest_features.VM_ROOM_WAITING if room else guest_features.WAITING
        if not await guest_features.current_guest(self.env.db, op.vm_id, known):
            return
        waiting = self.waiting_of(op)  # the wait may have ended during the two reads: then nothing is left to tell
        if waiting is None or waiting["reason"] != asked["reason"]:
            return
        self._told.add(op.id)
        answer = {"operation_id": op.id, "status": "pending", "waiting": waiting}
        try:
            async with await self.env.client(row) as client:
                await client.answer_pending(op.pending_id, {"status": "ok", "result": answer})
        except GuestError as exc:
            self.line(f"waiting_answer_failed operation_id={op.id} error={exc.code}")
            return
        self.line(f"waiting_answered operation_id={op.id} reason={waiting['reason']}")

    def vm_wait(self, operation_id: str, said: str | None, end: float) -> None:
        """The hub's last word on the VM start of an operation (`workvm.manager.Deps.wait_said`, after each poll):
        `said` is its sentence with the reason and the figures while the start waits for room, None once it waits no
        more; `end` is the wall-clock time the wait ends. The first sentence answers the open MCP call at once
        (`_tell_waiting`), in the background: the next poll never waits for the guest."""
        if said is None:
            self._vm_waits.pop(operation_id, None)
            return
        first = operation_id not in self._vm_waits
        self._vm_waits[operation_id] = (said, end)
        if first:
            telling = asyncio.create_task(self._tell_vm_wait(operation_id), name=f"tell-vm-wait-{operation_id}")
            self._telling.add(telling)
            telling.add_done_callback(self._telling.discard)

    def start_wait(self, operation_id: str, said: str | None, seconds: float) -> None:
        """Why the subagent of a `subagent.request` does not run yet (`subagents.remote.Remote.start`, before each
        pause of `seconds`), None once the request waits no more. Unlike `vm_wait` it answers no open call early: a
        start usually ends within the call, and the `pending` answer after `PENDING_AFTER_S` carries the reason."""
        if said is None:
            self._start_waits.pop(operation_id, None)
        else:
            self._start_waits[operation_id] = (said, seconds)

    async def _tell_vm_wait(self, operation_id: str) -> None:
        """`_tell_waiting` for `vm_wait`: it only informs, so a failure is logged and never ends the start."""
        try:
            op = await self.load(operation_id)
            if op is not None:
                await self._tell_waiting(op)
        except (psycopg.Error, GuestError) as exc:
            self.line(f"wait_report_failed operation_id={operation_id} error={type(exc).__name__}")

    async def test_vm(self, operation_id: str, word: str) -> None:
        """Report whether the VM of an executing `test.run` runs its command now (`operations.test_vm`, ADR-4759): it
        only informs, so a failure of the store is logged and never ends the run."""
        said = test_vm.field(test_vm.TYPE, word, self.env.desired)
        if not said:
            return
        transition = {"operation_id": operation_id, "state": "executing", **said, "at": self.env.at()}
        try:
            async with self.env.transaction() as conn:
                await self.env.outbox.enqueue(conn, "operation_transition", transition)
        except psycopg.Error as exc:
            self.line(f"test_vm_report_failed operation_id={operation_id} error={type(exc).__name__}")

    async def _inform_wait(self, op: Operation, *, tell: bool) -> None:
        """`_report_wait` (and `_tell_waiting` when `tell`) while the executor waits for GitHub's quota: they only
        inform, so a failure of the store or the guest in them is logged and never ends the operation (review 2 of
        HOT-52)."""
        try:
            await self._report_wait(op.session_id)
            if tell:
                await self._tell_waiting(op)
        except (psycopg.Error, GuestError) as exc:
            self.line(f"wait_report_failed operation_id={op.id} error={type(exc).__name__}")

    async def _report_wait(self, session_id: str) -> None:
        """The outbox item `session_wait` with `cause: github_quota` when the earliest end of the GitHub quota waits
        of the session's operations changed (`null` when none waits any more), towards a hub that takes it
        (`GITHUB_WAIT_API`): the task's overview shows "waiting for GitHub quota" with the time of the next check."""
        if self.env.context is None or not policy.api(self.env.desired, GITHUB_WAIT_API):
            return
        ends = [end for reason, end, sid in self._quota_until.values() if sid == session_id and reason == QUOTA_REASON]
        until = min(ends) if ends else None
        if self._reported.get(session_id) == until or (until is None and session_id not in self._reported):
            return
        body = {
            "session_id": session_id,
            "wait_until": None if until is None else session_records.time_text(until),
            "dfx_choice": False,
            "cause": QUOTA_REASON,
            "at": self.env.at(),
        }
        async with self.env.transaction() as conn:
            await self.env.outbox.enqueue(conn, "session_wait", body)
        if until is None:
            self._reported.pop(session_id, None)
        else:
            self._reported[session_id] = until
        self.line(f"github_wait session_id={session_id} until={body['wait_until']}")

    # -- registration --------------------------------------------------------------------------------------------

    def _github_api_url(self) -> str | None:
        """The GitHub API the runner's own client is configured for (`config.github_api_url`), whose host the review
        facts of a `web.request` count as GitHub's (`review_once.github_hosts`); None for a context without one."""
        found = getattr(getattr(self.env.context, "config", None), "github_api_url", None)
        return found if isinstance(found, str) else None

    async def _prepare(
        self, op: Operation, deadline: float, error: dict[str, Any] | None, checked: dict[str, Any]
    ) -> Operation | None:
        """The stored registration body; None when no workgroup key arrived before `deadline`."""
        refused = error
        while True:
            # ADR-3800: a hub before `limits.api` 20 does not decide which run a session re-runs. One state of the hub
            # answers it and builds the facts, read anew after every wait: the hub may have changed in between.
            desired = self.env.desired
            error = refused or rerun_facts.older_hub(op.type, checked.get("data", {}), desired)
            try:
                async with self.env.transaction() as conn:
                    built = await register.build(
                        conn,
                        sealer=self.sealer,
                        storage_key=self.env.storage_key,
                        op=op,
                        at=self.env.at(),
                        error_code=None if error is None else str(error["code"]),
                        params=checked.get("params", op.params),
                        extra=checked.get("dedupe", {}),
                        attribution=checked.get("data", {}),
                        label_facts=label_ci.hub_takes_facts(self.env.desired),
                        label_person=label_ci.hub_takes_person(self.env.desired),
                        review_facts=review_once.hub_takes_facts(self.env.desired),
                        review_models=review_once.hub_takes_models(self.env.desired),
                        mac_facts=register.hub_books_macs(self.env.desired),
                        release_names=merge_release.release_names(self.env.desired),
                        github_api_url=self._github_api_url(),
                        dispatch_facts=dispatch_facts.hub_takes_facts(self.env.desired),
                        merge_targets=merge_release.hub_takes_target(self.env.desired),
                        ready_targets=ready_target.hub_takes(self.env.desired),
                        taken=record_fields.taken(self.env.desired),
                        todo_facts=register.hub_takes_todos(self.env.desired),
                        todo_texts=register.hub_names_texts(self.env.desired),
                        page_facts=pull_page.hub_takes(self.env.desired),
                        mirror_targets=rights.hub_takes(self.env.desired),
                        rerun_targets=rerun_facts.hub_takes(desired),
                        review_pulls=review_pull.hub_takes(desired),
                        git_mirror=gitmirror_facts.hub_takes(desired),
                    )
                    if built.size_exceeded and error is None:
                        error = {"code": "size_exceeded", "message": "The parameters are too large."}
                    if built.key_conflict and error is None:
                        error = CheckFailed(
                            "params_invalid",
                            pointers=["/idempotency_key"],
                            message="The idempotency key was already used for another request of this task.",
                        ).error()
                    if error is not None and op.local_error is None:
                        checked = {"error": error}
                    slot = built.body["dedupe"]
                    tag = None if slot is None else slot["tag"]
                    await records.update(conn, op.id, registration=built.body, checked=checked, dedupe_tag=tag)
                return await self._reload(op.id)
            except register.NoKey:
                remaining = deadline - self.env.clock()
                if remaining <= 0:
                    return None
                self.line(f"waiting_for_key operation_id={op.id}")
                await self.sleep(min(KEY_WAIT_S, remaining))

    async def _register(self, op: Operation) -> Operation:
        if op.registration is None:
            found = await self._checks(op)
            if found is None:
                return op
            op, error, checked = found
            deadline = self.env.clock() + max(0.0, EXPIRY_S - self._since_start(op))
            prepared = await self._prepare(op, deadline, error, checked)
            if prepared is None:
                return await self._expire(op)
            op = prepared
        else:
            deadline = self.env.clock() + max(0.0, EXPIRY_S - self._since_start(op))
        assert op.registration is not None
        decision = await self.registrar.send(op.id, op.registration, deadline)
        if decision is None:
            return await self._expire(op)
        return await self._decide(op, decision)

    async def _store(self, write: Callable[[Any], Awaitable[None]]) -> None:
        """One transaction, tried `STORE_ATTEMPTS` times on store errors (1 s, 2 s): an outcome that exists must not
        be lost to a dropped connection (the next scan would find the row `executing` and fail it `timeout`)."""
        attempt = 0
        while True:
            try:
                async with self.env.transaction() as conn:
                    await write(conn)
                return
            except psycopg.Error as exc:
                attempt += 1
                self.line(f"store_failed attempt={attempt} error={type(exc).__name__}")
                if attempt == STORE_ATTEMPTS:
                    raise
                await self.sleep(ANSWER_BACKOFF_S * 2 ** (attempt - 1))

    async def _final(
        self,
        op: Operation,
        state: str,
        answer: dict[str, Any],
        *,
        error_code: str | None,
        retryable: bool | None,
        event: bool = True,
        transition: Mapping[str, Any] | None = None,
    ) -> Operation:
        """A final state the hub decided (`rejected`, `denied`), an expiry or a refusal: the `operation.result` event
        with the error (when the hub knows the operation, `event`), the transition (`expired`) and the answer."""
        fields: dict[str, object] = {"state": state, "error_code": error_code, "answer": answer}
        if retryable is not None:
            fields["retryable"] = retryable
        if op.local_error is not None:
            # the guest answered the session itself (`rejected` at once); nothing is sent again
            fields["answered_at"] = self.now()
        at, event_id = self.env.at(), uuid7()
        error = answer.get("error")
        key = await records.task_key(op.task_id)  # the answer is sealed with it; no file work in the transaction

        async def write(conn: Any) -> None:
            if event:
                body = {"operation_id": op.id, "status": state, **_connection_of(op), "error": error}
                await self.env.outbox.enqueue(conn, "event", self._result_draft(op, event_id, body, at))
                fields["result_event_id"] = event_id
            if transition is not None:
                # a transition is only written for an operation the hub knows, always after its result event
                item = {**transition, "result_event_id": event_id, "at": at}
                await self.env.outbox.enqueue(conn, "operation_transition", item)
            await records.update(conn, op.id, key, **fields)

        await self._store(write)
        self.line(f"final operation_id={op.id} state={state} error_code={error_code}")
        await self._child_order_settled(op)
        return await self._reload(op.id)

    async def _child_order_settled(self, op: Operation) -> None:
        """The operation that asked for a child session ended (ADR-818 section 5): the order its registration answer
        named for the child (`model.orders.remember`) is dropped unless a session of the child lives - then its start
        took the order, and it is dropped once the device state lists the child or the child ended
        (`model.orders.forget`). So an operation that ended without a session leaves no order behind whose record this
        device would keep opening (`model.orders.records`, `model.operator.refresh_shared`)."""
        child = op.child_session_id
        if child is None:
            return
        async with store_session(self.env.db) as conn:
            known = await session_records.get(conn, child)
        if known is None or known.state in session_records.FINAL:
            orders.drop(self.env.context, child)

    def _local_error(self, op: Operation) -> dict[str, Any] | None:
        if op.local_error is not None:
            return op.local_error
        error = (op.checked or {}).get("error")
        return error if isinstance(error, dict) else None

    def _child_model(self, op: Operation, params: Mapping[str, Any]) -> dict[str, str]:
        """`child_model` of the registration of a `subagent.request` that asks for a model, towards a hub that decides
        the model access of the child for it (`register`, ADR-818 section 5); empty otherwise."""
        model = params.get("model_id")
        if op.type != "subagent.request" or not isinstance(model, str):
            return {}
        return {"child_model": model} if orders.obeys(self.env.desired) else {}

    def _child_compaction(self, op: Operation, params: Mapping[str, Any]) -> dict[str, str]:
        """`child_compaction` of the registration of a `subagent.request` (ADR-5798), only towards a hub that says it
        takes it: what the request named, `task` for none - the answer then names at how many tokens the child compacts;
        empty otherwise."""
        desired = self.env.desired
        if op.type != "subagent.request" or desired is None or desired.get(register.CHILD_COMPACTION) is not True:
            return {}
        named = params.get("early_compaction")
        return {register.CHILD_COMPACTION: "task" if named is None else "on" if named else "off"}

    async def _decide(self, op: Operation, decision: register.Decision) -> Operation:
        local = self._local_error(op)
        if local is not None and decision.state in ("accepted", "duplicate"):
            return await self._contradicted(op, decision, clean_error(local))
        if decision.state == "accepted":
            async with self.env.transaction() as conn:
                await records.update(conn, op.id, state="accepted", child_session_id=decision.child_session_id)
                kept = _answered(op, decision)
                if kept:
                    await records.update(conn, op.id, checked={**(op.checked or {}), **kept})
                if decision.child_session_id is not None and decision.child_profile_named:
                    await profile_state.remember_child(conn, decision.child_session_id, decision.child_profile)
                if decision.child_session_id is not None and decision.child_elsewhere:
                    # ADR-631 section 7: the child runs on another device, which the hub reaches for this device
                    known = datetime.fromtimestamp(self.env.wall(), UTC)
                    await subagent_remote.record(conn, op, decision.child_session_id, known)
            if decision.child_session_id is not None and decision.child_access_named and not decision.child_elsewhere:
                # the child starts here before a device state lists it: its order comes with this answer (ADR-818),
                # and with it the model the hub decided that order for; a child placed on another device gets its
                # order from that device's state
                orders.remember(
                    self.env.context, decision.child_session_id, decision.child_access, decision.child_model
                )
            cpus = None if decision.child_elsewhere else decision.child_vm_cpus
            if decision.child_session_id is not None and cpus is not None:
                # ADR-1085: the size of a new VM of the child, until a device state lists it with its `vm_cpus`
                orders.remember_cpus(self.env.context, decision.child_session_id, cpus)
            if decision.child_session_id is not None and decision.child_program is not None:
                # ADR-1027: the child's agent program, until a device state lists it with its `agent_program`
                orders.remember_program(self.env.context, decision.child_session_id, decision.child_program)
            if decision.child_session_id is not None and decision.child_compact_tokens is not None:
                # ADR-5798: at how many tokens the child compacts, until a device state lists it with its own
                orders.remember_compact_tokens(
                    self.env.context, decision.child_session_id, decision.child_compact_tokens
                )
            return await self._reload(op.id)
        if decision.state == "duplicate":
            async with self.env.transaction() as conn:
                await records.update(conn, op.id, state="duplicate", duplicate_of=decision.duplicate_of)
            return await self._reload(op.id)
        if decision.state == register.REFUSED:
            code = "rights_denied" if decision.status == 403 else "upstream_error"
            error = {"code": code, "message": "The hub refused the registration."}
            answer = {"operation_id": op.id, "status": "failed", "error": error}
            return await self._final(op, "failed", answer, error_code=code, retryable=False, event=False)
        assert decision.error_code is not None
        local_rejection = decision.state == "rejected" and local is not None
        error = clean_error(local) if local_rejection else await self._refused(op, decision)  # type: ignore[arg-type]
        answer = {"operation_id": op.id, "status": decision.state, "error": error}
        return await self._final(op, decision.state, answer, error_code=decision.error_code, retryable=None)

    async def _refused(self, op: Operation, decision: register.Decision) -> dict[str, Any]:
        """`_refusal`, but a verdict refused with `not_reviewer` while this device had not reported the task's operation
        on the pull request (`contexts.store.unreported`) says so (`review_record.unreported`): the session gives the
        same verdict again later instead of reading the pull request again. The hub's decision and code stay."""
        error = self._refusal(op, decision)
        if op.type != review_record.TYPE or decision.record_refused != review_record.NOT_REVIEWER:
            return error
        repo, number = str(op.params["repo"]), int(op.params["number"])
        async with self.env.transaction() as conn:
            waiting = await context_store.unreported(conn, op.task_id, repo, number, since=op.created_at)
        return {**error, "message": review_record.unreported()} if waiting else error

    def _refusal(self, op: Operation, decision: register.Decision) -> dict[str, Any]:
        """The error object of a refusal the hub decided, which it answers with its code only: every refusal names its
        reason - from the facts of the pre-check where they tell it (the missing fact of the label `ci`, ADR-983; the
        existing review comment, ADR-1145; the subagent limits; a review comment the hub ended and says so,
        `Decision.review_ended`; a review comment whose registration named its facts, `_review_shape`), else the reason
        of the code (`failures.hub_reason`), whose outdated-runner sentence of a review comment is left for a
        registration without facts. A review comment the hub refuses with `params_invalid` without that flag never
        names `review.verdict`: the code and the facts alone do not tell the hub's end of the comment (`reviews.ended`)
        from its refusal of a merge signal of the wrong shape (`reviews.shaped`), so the sentence names the shape's
        field where the facts show it wrong."""
        code = str(decision.error_code)
        data = (op.checked or {}).get("data") or {}
        repo, number = op.params.get("repo"), op.params.get("number")
        if code == "limit_exceeded" and op.type == subagent_store.OP_TYPE:
            text = subagent_limits.denied_message(subagent_limits.of(self.env.desired))
        elif code == review_once.CODE:
            models = review_once.hub_takes_models(self.env.desired)
            text = review_once.message(data.get(review_once.DATA), repo, number, models=models)
        elif code == label_ci.CODE:
            # a web request notes no facts in its pre-check: the registration reads them from its parameters
            web = op.type == label_ci.WEB
            facts = label_ci.web_facts(op.params).registration() if web else data.get(label_ci.DATA)
            text = label_ci.message(op.type, facts, data.get(label_ci.DETAIL), repo, number)
        elif (decision.state, code, op.type) == ("rejected", "rights_denied", dispatch_facts.TYPE):
            # the hub's check H4c (ADR-1259 section 3): its only rejection of this type with that code, by its reason
            text = dispatch_facts.sentence(decision.dispatch_refused, data.get(dispatch_facts.BASE))
        elif (decision.state, code, op.type) == ("rejected", "rights_denied", rerun_facts.TYPE):
            # the hub's check H4d (ADR-3800): its only rejection of this type with that code, by its reason
            text = rerun_facts.sentence(decision.rerun_refused)
        elif (decision.state, code, op.type) == ("rejected", "rights_denied", ready_target.TYPE):
            # the hub's check H3e (WP-29b of ADR-1932): its only rejection of this type with that code, by its reason
            text = ready_target.message(decision.ready_refused)
        elif (recorded := record_fields.refusal(op.type, decision)) is not None:
            # the hub's checks H3f, H3g and H3h (pull request records): the record it refused, by its kind's sentence
            text = recorded
        elif decision.mac_refused is not None:
            # the hub's step 5c (ADR-1106), named by the hub itself: which of its two refusals `workvm_unavailable`
            text = failures.MAC_REFUSALS[decision.mac_refused]
        elif op.type == subagent_store.OP_TYPE and (decision.child_refused is not None or code == "params_invalid"):
            # the hub's check H4b (ADR-4487): the refused parameter, why, and what is allowed
            refused = decision.child_refused
            text = child_refusal.NEUTRAL if refused is None else child_refusal.message(refused)
            return {"code": code, "message": text, **failures.contract_pointers(child_refusal.pointers(refused))}
        elif decision.review_ended and op.type in failures.REVIEW_TYPES:
            # the hub's check H3b while `records_decide` is on, named by the hub itself: the record replaces the comment
            text = failures.REVIEW_ENDED
        elif (shape := _review_shape(op.type, code, data)) is not None:
            # the hub's check H3b of the merge signal's shape (`reviews.shaped`, ADR-2294): the field to change
            text = shape
        else:
            text = hub_reason(op.type, decision.state, code, needs=decision.outdated_needs)
        return {"code": code, "message": text}

    async def _contradicted(self, op: Operation, decision: register.Decision, error: dict[str, Any]) -> Operation:
        """The hub accepted (or found a duplicate for) an operation registered as rejected: the hub is not trusted
        (00 §3 B2), so it is never executed and no original's result is returned. An `accepted` one is ended
        `failed` with the local code (event and transition release the hub's slot); the session gets `rejected`."""
        self.line(f"hub_contradiction operation_id={op.id} decision={decision.state}")
        answer = {"operation_id": op.id, "status": "rejected", "error": error}
        if decision.state == "duplicate":
            return await self._final(op, "rejected", answer, error_code=error["code"], retryable=None)
        transition = {"operation_id": op.id, "state": "failed", "error_code": error["code"], "retryable": False}
        # the result event keeps the refusal's message and pointers: `task operations` shows the reason from it
        failed = {**error, "retryable": False}
        result = {**answer, "status": "failed", "error": failed}
        op = await self._final(op, "failed", result, error_code=error["code"], retryable=False, transition=transition)
        key = await records.task_key(op.task_id)
        async with self.env.transaction() as conn:
            await records.update(conn, op.id, key, answer=answer)
        return await self._reload(op.id)

    async def _expire(self, op: Operation, code: str = "hub_unreachable") -> Operation:
        """`expired`: no decision within 10 min (`hub_unreachable`), or `accepted` too long (`timeout`). When the
        registration was sent, the hub may know the operation: the event and the `expired` transition release its
        slot (a hub that does not know it skips the items)."""
        message = "The hub could not be reached." if code == "hub_unreachable" else "The operation was not started."
        error = {"code": code, "message": message, "retryable": True}
        answer = {"operation_id": op.id, "status": "failed", "error": error}
        known = op.registration is not None
        transition = {"operation_id": op.id, "state": "expired", "error_code": code} if known else None
        return await self._final(
            op, "expired", answer, error_code=code, retryable=True, event=known, transition=transition
        )

    async def _moved(self, op: Operation) -> bool:
        """Whether an unregistered operation is refused for a move (ADR-631): the journal refused it, the task's gate is
        closed or its session leaves (this daemon's memory), or - read from the store, so it holds after a restart,
        when that memory started empty - its session or its main session was released or cut here and still stops
        (`moving.session_moving`)."""
        moves = moves_of(self.env.context)
        if moves.refuses(op.id, op.session_id) or moves.closed(op.task_id, op.session_id):
            return True
        async with self.env.transaction() as conn:
            return await session_moving(conn, op.session_id)

    async def _moving(self, op: Operation) -> Operation:
        """An operation the gate or the leaving mark of a move refused (ADR-631, `sessions.moving`): `expired` before
        its registration, so the hub never knows it (no event, no transition), and retryable for the session with
        `MOVING` - nothing of it ran."""
        error = {"code": "upstream_error", "message": MOVING, "retryable": True}
        answer = {"operation_id": op.id, "status": "failed", "error": error}
        return await self._final(op, "expired", answer, error_code="upstream_error", retryable=True, event=False)

    # -- execution -----------------------------------------------------------------------------------------------

    async def _execute(self, op: Operation) -> Operation:
        executor = self.executors.get(op.type)
        session = await self._session(op)
        if executor is None or session is None:
            return await self._finish(op, failure=OperationFailed("unknown_type" if session else "not_found"))
        waits = test_vm.field(op.type, test_vm.WAITING, self.env.desired)
        transition = {"operation_id": op.id, "state": "executing", **waits, "at": self.env.at()}
        async with self.env.transaction() as conn:
            # a drain and this step serialize on its lock (`drain.py`): held, the operation stays `accepted`
            held = await drain.hold(conn, op.type, self.now())
            if not held:
                await self.env.outbox.enqueue(conn, "operation_transition", transition)
                await records.update(conn, op.id, state="executing")
        if held:
            if op.id not in self.drain_held:
                self.drain_held.add(op.id)
                self.line(f"drain_held operation_id={op.id} type={op.type}")
            return op
        op = await self._reload(op.id)
        result, failure = await self._attempts(op, session, executor)
        return await self._finish(op, result=result, failure=failure)

    async def _resume(self, op: Operation) -> Operation:
        """Take up an operation of `drain.RESUMABLE` the daemon stopped in (module docstring, step 4): its executor runs
        again with `resumed`, on the attempt it was in, so a restart costs no attempt by itself and an operation that
        every restart interrupts again still ends with its attempts. It is `executing` at the hub already."""
        executor = self.executors.get(op.type)
        session = await self._session(op)
        if executor is None or session is None:
            return await self._finish(op, failure=OperationFailed("unknown_type" if session else "not_found"))
        self.line(f"resumed operation_id={op.id} type={op.type} attempt={op.attempt}")
        result, failure = await self._attempts(op, session, executor, resumed=True)
        return await self._finish(op, result=result, failure=failure)

    async def _attempts(
        self, op: Operation, session: LocalSession, executor: Executor, *, resumed: bool = False
    ) -> tuple[dict[str, Any] | None, OperationFailed | None]:
        checked = op.checked or {}
        params = checked.get("params", op.params)
        data = checked.get("data", {})
        attempt = max(op.attempt - 1, 0) if resumed else 0
        quota_waited = 0.0
        while True:
            attempt += 1
            async with self.env.transaction() as conn:
                await records.update(conn, op.id, attempt=attempt)
            last = attempt > len(RETRY_DELAYS)
            ctx = OperationContext(
                self.env.context, op, session, params, data, attempt, self.env, resumed=resumed, last=last
            )
            note = quota.Note()
            tokens = quota.NOTE.set(note), quota.CALLER.set((op.type, op.session_id))
            try:
                result: object = await executor(ctx)
            except OperationFailed as failed:
                # a copy: the traceback of `failed` holds this frame and those of the refused call with both its bodies
                failure = OperationFailed(
                    failed.code,
                    retryable=failed.retryable,
                    retry_after=failed.retry_after,
                    message=failed.message,
                    cause=failed.cause,
                )
            except github_app.NotInstalled as missing:  # the company account's App does not reach the repository
                message = ops.not_installed(self.env.context, missing).message
                return None, OperationFailed("repo_not_accessible", message=message)
            except Exception as exc:
                self.line(f"executor_failed operation_id={op.id} error={type(exc).__name__}")
                return None, OperationFailed("upstream_error")
            else:
                if isinstance(result, dict):
                    return result, None
                return None, OperationFailed("upstream_error")
            finally:
                quota.NOTE.reset(tokens[0])
                quota.CALLER.reset(tokens[1])
            if not failure.retryable:
                return None, failure
            wait = None if note.seconds is None else max(note.seconds + QUOTA_MARGIN_S, QUOTA_MIN_WAIT_S)
            if wait is not None and quota_waited + wait <= QUOTA_HOLD_S:
                # GitHub's quota is used up: wait for its reset, which is no attempt of the operation (HOT-52)
                quota_waited += wait
                attempt -= 1
                self.line(f"quota_wait operation_id={op.id} seconds={int(wait)}")
                self._quota_until[op.id] = (QUOTA_REASON, self.env.wall() + wait, op.session_id)
                try:
                    await self._inform_wait(op, tell=True)
                    await self.sleep(wait)
                finally:
                    self._quota_until.pop(op.id, None)
                await self._inform_wait(op, tell=False)
                continue
            retry_after = failure.retry_after or 0.0
            if last or retry_after > RETRY_AFTER_MAX_S:
                return None, OperationFailed(failure.code, retryable=True, message=failure.message)
            self.line(f"retry operation_id={op.id} attempt={attempt} code={failure.code}")
            await self.sleep(max(RETRY_DELAYS[attempt - 1], retry_after))

    def _result_draft(self, op: Operation, event_id: str, body: dict[str, Any], at: str) -> dict[str, Any]:
        """The `operation.result` event; it carries the operation's dedupe tag when it has one, so a duplicate on any
        device takes this result only for a request of the same tag (`results.original_outcome`)."""
        if op.dedupe_tag is not None:
            body = {**body, "dedupe_tag": op.dedupe_tag}
        return event_draft(
            id=event_id,
            org=op.org_id,
            scope="wg",
            scope_id=op.wg_id,
            wg=op.wg_id,
            task=op.task_id,
            session=op.session_id,
            kind="operation.result",
            ref=op.id,
            ts=at,
            body=body,
        )

    async def _finish(
        self, op: Operation, *, result: dict[str, Any] | None = None, failure: OperationFailed | None = None
    ) -> Operation:
        """`operation.result` event, then the transition, and the stored answer, in one transaction."""
        core = None
        if failure is None and op.type in involvement.WRITTEN:
            # the hub's list before the transaction, so a write names its head also before any round read the list
            core = await involvement.core_known(self.client, self.line)
        at, event_id = self.env.at(), uuid7()
        connection = _connection_of(op)
        shown = None if result is None else records.stripped(result)  # device-only keys: the plain column alone
        if failure is None:
            assert shown is not None
            # the event carries the result's stored form, without file contents; the session's answer below and the
            # sealed row keep the whole result on this device (`contentfree.result`, owner decision of 2026-12-12)
            kept = contentfree.result(op.type, shown)
            draft = self._result_draft(
                op, event_id, {"operation_id": op.id, "status": "succeeded", **connection, "result": kept}, at
            )
            try:
                check_draft(draft)
            except CryptoError:
                failure = OperationFailed("size_exceeded", message="The result is too large.")
        if failure is None:
            assert result is not None
            assert shown is not None
            status = "duplicate" if result.get("existing") is True else "succeeded"
            answer: dict[str, Any] = {"operation_id": op.id, "status": status, "result": shown}
            transition: dict[str, Any] = {"operation_id": op.id, "state": "succeeded", "result_event_id": event_id}
            head = involvement.written(op.type, op.org_id, op.params, result, core)
            if head is not None:  # the head a write of a branch published (ADR-695 addendum of 2026-12-29)
                transition["written"] = head
            fields: dict[str, object] = {"state": "succeeded", "result": result}
        else:
            code = known_code(failure.code)
            error: dict[str, Any] = {
                "code": code,
                "retryable": failure.retryable,
                "message": conforming_message(failure.message, code, refused=False),
            }
            body = {"operation_id": op.id, "status": "failed", **connection, "error": error}
            draft = self._result_draft(op, event_id, body, at)
            answer = {"operation_id": op.id, "status": "failed", "error": error}
            transition = {
                "operation_id": op.id,
                "state": "failed",
                "error_code": code,
                "retryable": failure.retryable,
                "result_event_id": event_id,
            }
            fields = {"state": "failed", "error_code": code, "retryable": failure.retryable}
        transition["at"] = at
        key = await records.task_key(
            op.task_id
        )  # result and answer are sealed with it; no file work in the transaction

        async def write(conn: Any) -> None:
            await self.env.outbox.enqueue(conn, "event", draft)
            await self.env.outbox.enqueue(conn, "operation_transition", transition)
            await records.update(conn, op.id, key, result_event_id=event_id, answer=answer, **fields)
            if op.type == "github.create_pull_request" and fields["state"] == "succeeded":
                await creations.keep_one(conn, op.id)  # the last lock of this transaction

        await self._store(write)
        self.line(f"final operation_id={op.id} state={fields['state']} error_code={fields.get('error_code')}")
        if op.type == "github.create_pull_request" and isinstance(repo := op.params.get("repo"), str):
            await creations.decided(self.env.context, repo)  # who opened it, and the hub learns it at once
        await self._child_order_settled(op)
        return await self._reload(op.id)

    # -- runs handed over before the withdrawal (ADR-631, addendum of 2026-12-12) ----------------------------------

    async def _withdrawn(self, op: Operation) -> Operation:
        """An accepted `test.run` an older runner of this device handed to another device (`handed_to`) or took from
        one (`handed_in`), also one such run found `executing` after the update: it is never run or waited for any
        more, it ends `failed` (`upstream_error`, retryable) with
        `WITHDRAWN`. One this device handed away is its own session's: the event and the transition tell the hub. One it
        took belongs to a session of another device: no event and no transition of this device, and no session here
        waits for its answer (`process`)."""
        error = {"code": "upstream_error", "retryable": True, "message": WITHDRAWN}
        answer: dict[str, Any] = {"operation_id": op.id, "status": "failed", "error": error}
        own = "handed_in" not in (op.checked or {})
        transition = {"operation_id": op.id, "state": "failed", "error_code": "upstream_error", "retryable": True}
        return await self._final(
            op,
            "failed",
            answer,
            error_code="upstream_error",
            retryable=True,
            event=own,
            transition=transition if own else None,
        )

    # -- duplicates ----------------------------------------------------------------------------------------------

    async def _original(self, conn: Any, op: Operation) -> results.Outcome | None:
        assert op.duplicate_of is not None
        return await results.original_outcome(
            conn, self.env.storage_key, op.duplicate_of, wg_id=op.wg_id, tag=op.dedupe_tag
        )

    async def _original_is_local(self, original: str) -> bool:
        return await self.load(original) is not None

    async def _duplicate(self, op: Operation) -> Operation:
        assert op.duplicate_of is not None
        deadline = self.env.clock() + max(0.0, MCP_WAIT_S - self.elapsed(op))
        local = await self._original_is_local(op.duplicate_of)
        while True:
            if not local:
                # by its name, wherever it lies: below the position the device began the workgroup's scope at (ADR-538
                # section 6a) or above what the pull has reached; nothing once the device keeps it
                await results.fetch_named(self.env.context, self.env.db, op.wg_id, {op.duplicate_of: None})
            async with store_session(self.env.db) as conn:
                outcome = await self._original(conn, op)
            remaining = deadline - self.env.clock()
            if outcome is not None or remaining <= 0:
                break
            await self.sleep(min(DUPLICATE_POLL_S, remaining))
        answer = self.duplicate_answer(op, outcome)
        key = await records.task_key(op.task_id)
        async with self.env.transaction() as conn:
            await records.update(conn, op.id, key, answer=answer)
        return await self._reload(op.id)

    @staticmethod
    def duplicate_answer(op: Operation, outcome: results.Outcome | None) -> dict[str, Any]:
        if outcome is None:
            return {"operation_id": op.id, "status": "pending", "duplicate_of": op.duplicate_of}
        if outcome.status == "succeeded":
            return {
                "operation_id": op.id,
                "status": "duplicate",
                "duplicate_of": op.duplicate_of,
                # an original of another device is known by its stored form only (`contentfree.answer`); never a
                # device-only key, whatever form the original is known by (`records.DEVICE_ONLY`)
                "result": contentfree.answer(op.type, records.stripped(outcome.result or {})),
            }
        assert outcome.error is not None
        return {"operation_id": op.id, "status": "failed", "error": clean_error(outcome.error, refused=False)}

    # -- answer --------------------------------------------------------------------------------------------------

    async def _deliver(self, op: Operation) -> None:
        assert op.answer is not None
        row = await vm_records.get(self.env.db, op.vm_id)
        gone = None if row is None else await self._gone(op, row)
        delivered = row is None or gone is not None
        if row is None:
            self.line(f"answer_unroutable operation_id={op.id} vm_id={op.vm_id}")
        elif gone is not None:
            self.line(f"answer_undeliverable operation_id={op.id} vm_id={op.vm_id} reason={gone}")
        sent = op.answer
        if not delivered:  # a guest before HOT-33 or ADR-390 gets the form it knows (`guest_features`)
            sent = await guest_features.answer_for(self.env.db, op.vm_id, sent, op.type)
        for attempt in range(0 if delivered else ANSWER_ATTEMPTS):
            assert row is not None
            try:
                async with await self.env.client(row) as client:
                    await client.answer_pending(op.pending_id, {"status": "ok", "result": sent})
                delivered = True
            except GuestRefused as exc:
                self.line(f"answer_refused operation_id={op.id} error={exc.error}")
                delivered = True
            except GuestError as exc:
                self.line(f"answer_failed operation_id={op.id} attempt={attempt + 1} error={exc.code}")
                if attempt + 1 < ANSWER_ATTEMPTS:
                    await self.sleep(ANSWER_BACKOFF_S * 2**attempt)
                continue
            break
        if not delivered:
            first = self.unanswered.setdefault(op.id, self.env.clock())
            waited = self.env.clock() - first
            # also when the scan would no longer come back to it (`ANSWER_WINDOW_S`, less the `PERIOD_S` until the next
            # scan): nothing is left behind
            deadline = self.elapsed(op) + ANSWER_GIVE_UP_S - waited
            if waited >= ANSWER_GIVE_UP_S or deadline >= ANSWER_WINDOW_S - PERIOD_S:
                self.line(
                    f"answer_abandoned operation_id={op.id} vm_id={op.vm_id} reason=guest_unreachable"
                    f" seconds={int(waited)}"
                )
                delivered = True
        if not delivered:
            return
        self.unanswered.pop(op.id, None)
        # an MCP call answered `pending` with `waiting` before (`_tell_waiting`) learns the end like a late one
        told = op.id in self._told
        late = op.answer.get("status") != "pending" and (self.elapsed(op) >= PENDING_AFTER_S or told)
        if late:
            self._told.discard(op.id)  # kept until the end was delivered: a later delivery still sends the notice
            if op.local_error is None and op.id not in self.finished:
                self.finished.add(op.id)
                await self._notify(op)
        # stored after the notice: a daemon that stops in between delivers the answer again after its start and sends
        # the notice with the same ping ID (`op_finished`), so a session waiting for its wake is never left waiting
        async with self.env.transaction() as conn:
            await records.update(conn, op.id, answered_at=self.now())

    async def _gone(self, op: Operation, row: vm_records.VmRow) -> str | None:
        """Why no agent on the VM `row` can take the answer of `op` any more (module docstring, step 7), None while one
        may: the VM does not run, the session ended or runs on another VM now."""
        if row.state != "running":
            return f"vm_{row.state}"
        session = await self._session(op)
        if session is None or session.state in session_records.FINAL:
            return "session_ended"
        if session.vm_id != op.vm_id:
            return "session_moved"
        return None

    async def _notify(self, op: Operation) -> None:
        if self.notify is None:
            self.line(f"finished_unrouted operation_id={op.id} session_id={op.session_id}")
            return
        try:
            await self.notify(self.env.context, op)
        except Exception as exc:
            self.line(f"notify_failed operation_id={op.id} error={type(exc).__name__}")

    # -- get_operation (RUN-08) ----------------------------------------------------------------------------------

    async def answer(self, operation_id: str) -> dict[str, Any] | None:
        """The current MCP outcome of an operation of this device (`pending` while not final), None when unknown.
        Read through the read lane of the store (`store.pool.reader`, HOT-40): a session's read never waits behind the
        writers."""
        async with store_session(reader(self.env.db)) as conn:
            op = await records.get(conn, operation_id)
            if op is None:
                return None
            if op.answer is not None and op.answer.get("status") != "pending":
                return op.answer
            if op.duplicate_of is None:
                pending: dict[str, Any] = {"operation_id": op.id, "status": "pending"}
                waiting = self.waiting_of(op)
                if waiting is not None:
                    pending["waiting"] = waiting  # HOT-52: why and until when (a guest before `WAITING` loses it)
                return pending
            outcome = await self._original(conn, op)
        return self.duplicate_answer(op, outcome)

    async def wait_answer(self, operation_id: str, seconds: float) -> dict[str, Any] | None:
        """`answer` once it is final, or the last one after `seconds` (polled every second)."""
        deadline = self.env.clock() + seconds
        while True:
            found = await self.answer(operation_id)
            remaining = deadline - self.env.clock()
            if found is None or found["status"] != "pending" or remaining <= 0:
                return found
            await self.sleep(min(DUPLICATE_POLL_S, remaining))


def existing(context: Any) -> Pipeline | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Pipeline) else None


def keys_stored(context: Any) -> None:
    """This device stored a scope key (`reconcile.wraps.sync_wraps`, `platformkey.sync.sync`): the pipeline of this
    daemon, if it has one, checks what it holds again at once (`credentials.identities.generation`)."""
    found = existing(context)
    if found is not None:
        found.wake()


def install(context: Any, pipeline: Pipeline) -> Pipeline:
    """Make `pipeline` the daemon's pipeline; a `github` credential cached on this device wakes it (held operations,
    KOR-25)."""

    async def arrived(_owner: str, kind: str) -> None:
        if kind == "github":
            pipeline.wake()

    setattr(context, ATTRIBUTE, pipeline)
    credential_cache.subscribe_stored(context, arrived)
    return pipeline


def pipeline_for(context: Any) -> Pipeline | None:
    """The pipeline of this daemon over the session area's collaborators; None while the device is not enrolled."""
    found = existing(context)
    if found is not None:
        return found
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415

    service = service_for(context)
    sync = runtime(context)
    if service is None or sync is None:
        return None
    package = context.host.package
    built = Pipeline(
        service.env,
        client=sync.client,
        sealer=sync.pusher.sealer,
        executors=registry.executors(package),
        prechecks=prechecks(package),
        notify=finished_notifier(package),
        sleep=context.host.sleep,
    )
    return install(context, built)
