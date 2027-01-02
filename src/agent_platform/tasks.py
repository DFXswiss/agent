"""Tasks of the agent tool (stage c, 11-agent-access.md section 8.4; twin of `web/src/core/tasks/`): `task list`,
`task create`, `task prompt`, `task show`, `task follow`, `task wait` and `task queue`. An answer to an approval
(KOR-39, ADR-076 section 8) is a prompt whose first line is exactly `Approved.` or `Declined.`, followed by a blank
line and the comment when one is given (`answer_text`, the same text the web client sends).

`task wait` blocks, reading the chat after a position as `task follow` does, until the task no longer works (`idle`,
`closed`, `failed`, `waiting`) - an idle or waiting task with a prompt still in its queue still works, and so does one
whose main session's final message of the turn that just ended has not reached the hub yet (at most
`ANSWER_GRACE_S`) - or its time is up, and answers once: state, reason, the last answer of a main session (never a
subagent's), the pull request addresses the task's sessions and operations named, `timed_out`, `prompt_pending`,
`next_after` and, as `task show`, `agent_state` and `next_action` of the task's attention record. A task that no longer
works and whose record waits for a person's answer (`next_action` `answer` or `approve`: an open question or approval,
ADR-076 addendum 2026-12-14) has settled at once, without that grace, unless a prompt is still in its queue; while it
still works it is waited for as before.

Length (HOT-29): no command holds a whole chat. `task show` reads the newest `--limit` chat events (default
`SHOW_DEFAULT`) from the end and names `next_before`, the `--before` of the older ones; `task wait` reads the chat page
by page for the pull requests and its answer from the end; the hub's pages are bounded in bytes as well as in count,
and against an older hub the reader halves a page that is too large (`reader`).

The tool seals what the web client seals: a new task is `POST /v1/tasks` with the events `task.meta` (`{"title"}`,
derived from the prompt as `web/src/core/tasks/title.ts`, vectors `contracts/tasks/title.json`) and `prompt`
(`{"attachments": [], "text"}`) and, when one is chosen, the task's GitHub identity (`github_identity`, ADR-078 section
3; without it the identity is automatic), a further prompt is `POST /v1/tasks/{task}/prompts` (a Telegram text of the
hosted orchestrator, `telegramprompt`, adds `"channel": "telegram"` to the body; every reader here passes a prompt body
on as it is, so it shows the channel). Events are sealed for the
workgroup under its current epoch (`eventio.seal`: the key from the user's own wraps, checked against the verified
org log; refused while the workgroup's rotation is owed) and signed by the user's identity. Reading opens the task's
events of the workgroup scope with the one reader (`reader.settle`); an event whose key the user does not hold is
`locked`, one that does not verify is left out and counted. The chat includes the work VM events of the task's
sessions (`workvm.run`, `workvm.state`) and the errors the guest reported (`session.error`); `task show` keeps only
the latest `workvm.run` of a job, as the web's timeline, and both `task show` and `task follow` fold the waiting events
of held operations into one card per reason with its state (`waiting`). `task show` gives the task's runtime (from its
creation to its close, or to now while it is open). After a lost answer (`hub_unreachable`, `hub_timeout`) `task list`
shows whether the task exists; the
tool does not resend on its own.

ADR-075: `task create --device [--vm]` sends the chosen device and VM (`placement`; only a platform operator may name
one, rule E-78, and it is a preference the hub leaves when the device cannot take the task; without one the automatic
choice applies), and the task is created even when no device has room (it waits
`scheduling` with a reason). Without a choice, an admin's task in a workgroup without an assigned device first
assigns the first certified platform candidate (`ensure_device`, rule E-05, ADR-079; `assigned_device` in the answer),
as the web client does. `task show` prints the device and VM of the main session and, while the task waits, its
reason (`waiting`, a code of the closed list of `diagnose`).

ADR-087 (device failure; twin of `web/src/core/sessions/failover.ts`): `task show` prints `device_failure` when the
main session's row reports one - `interrupted_since` while the session's device failed (the hub sends `interrupted_at`
null once the session ended; contracts/changes/TASK-SESSION-FACTS.md; the task waits `scheduling/device_failed` and
continues there or on another device by itself), `continued_from` when the session continues a session lost to a
device failure (from the last synchronised checkpoint), and `text` saying both. Older hubs send neither field,
and a malformed value counts as missing. When the row's `cut` is true (ADR-631 section 6 step 4) `continued_from` is a
session whose turn was cut on a device short of room, and `text` names that move instead of a device failure; the
web's twin follows with ADR-631's step 6. When the row's `model_outdated` is true (ADR-641 section 2 as amended)
`continued_from` is a session the hub ended because it waited to start on a device that does not run the task's chosen
model, and `text` says the task continues on a device that runs it instead of a device failure. When the row's
`runner_not_updated` is true `continued_from` is a resting session the hub moved off an online device whose runner
stayed below the minimum version after a release, and `text` says the task continued after a release on an updated
device.

The queue (ADR-083 section 3; twin of `web/src/core/chat/queue.ts`): `task queue` lists the task's prompts not yet
delivered to a live main session in event order (`GET /v1/tasks/{task}/queue`) - position, prompt event, author,
whether the hub received it from the author's agent (`via_agent`), holding session and device, state (`waiting`,
`waiting_for_device`, `withdrawing`) and `undelivered` (null, or `{since, reason, text}` for a prompt the hub marks as
still not delivered after its fixed period, with the reason as a sentence) - and the task's withdrawals with their
outcome (`withdrawn`, `withdrawing`, `too_late`). `task prompt --cancel EVENT` withdraws one's own waiting prompt
(`POST /v1/tasks/{task}/prompts/{event}/withdraw`): `withdrawn` at once, or `withdrawing` until the session's device
decides; a device that cannot decide yet is `peer_outdated`.

KOR-52 (ADR-095): the task rows of `task list` and `task show` carry the main agent as people see it (`agent`:
`<name> #<number>`, with `number` and `name_source`; `agentnames`).

KOR-75 (ADR-098 section 3): `task create --mode NAME` (repeatable) chooses working modes with the task (`modes` of
`POST /v1/tasks`; a refusal as `modes.refusal`), and `task show` lists the modes that are on (`modes`, `modes_line`;
`modes.view`).

The web's tab "Details" (06-web.md section 5.2b): `task show` names the state of the task's agent as the hub derives
it (`agent_state` of the `attention` record of `GET /v1/tasks/{task}`: `working`, `waits`, `unknown`, `result`,
`question`, `merge`, `pull`, `assigned`, `starting`, `failed`, `paused`, `closed`, `none`; null without a record), since
when the task is in its state (`state_at`), every part of it that waits or is unknown (`waits`, ADR-4759), the record's
next step (`next_action`), the step of a task waiting for a place to run (`waiting_action` of the row) and its
`last_change` (the hub's `last_change_at`: the later of the last activity and the last state change; contracts/changes/
TASK-SESSION-FACTS.md). The runtime (`runtime_s`, `agent_platform.sessions.runtime_seconds`) is the hub's as well.
The tool computes none of them (contracts/changes/ATTENTION-STATE.md). It also names the number of the task's linked
pull requests and of those without an outcome as the row carries them (`pr_links`, `pr_open`; null from an older hub;
contracts/changes/PR-LINKS.md).

KOR-77 (ADR-107, E-41): the rows carry the ticket fields (`status`, `urgency`, `assignee_id`, `topic_id` and the
topic's name; `task show` also the sealed `description`, `github_org`, `github_repo`), and `task list` filters by them
(`agent_platform.tickets`: capture, edit, start and topics live there).

ADR-641: `task create --model MODEL` chooses the task's model (`model_id` of `POST /v1/tasks`, also in the answer; a
model the hub does not offer is `invalid_argument` `model_unknown`, `modelaccess.model_refusal`). The rows of `task
list` and `task show` carry the task's `model_id` (null: the person's default), and `task show` the model the main
session runs on (`main_session.model_id`).

ADR-1012: `task create --handling session|orchestrator` sends the task's handling (`handling` of `POST /v1/tasks`,
also in the answer; checked and behind the hub's switch `task_handling`, `agent_platform.handling`). The rows of `task
list` and `task show` name the task's `handling` while the hub has the switch on (`handling.Shown`).

The link of the task: the answers of `task create`, `task prompt` (also `--cancel`), `task follow` and `task wait`, the
task of `task show` and every row of `task list` carry `url` beside `task_id`, the task's page in the web client
(`agent_platform.weblinks`).

The to-dos of an order (DFXswiss/agent#2402): `task create --todo TEXT` (repeatable, at most 20) sends the sealed texts
of the task's first to-dos as `todos` of `POST /v1/tasks`, only while the hub has `task_todos` on, and names each
to-do with its text's event in the answer (`agent_platform.ordertodos`).

ADR-1148: `task show` names the urgency hold of the task's main session while the hub names one (`urgency_hold`: the
session, urgency, threshold, variant, since when and the figure now, with a sentence and the command that lifts it;
`urgencyhold.task_hold`); nothing of it without the field.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import (
    attachments,
    autofix,
    customfields,
    ordertodos,
    refusals,
    removed,
    stalled,
    tickets,
    urgencyhold,
)
from agent_platform.account import Account, KeyRing
from agent_platform.agentnames import agent_fields, name_events, read_names, without_names
from agent_platform.deviceretire import retired_devices
from agent_platform.diagnose import WAITING, chosen_access, hub_next, task_next, unfinished_beside, waits_of
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, seal
from agent_platform.handling import Shown
from agent_platform.handling import refusal as handling_refusal
from agent_platform.hub import segment
from agent_platform.modelaccess import model_choice, model_of, model_refusal
from agent_platform.modes import mode_names, refusal
from agent_platform.modes import view as mode_view
from agent_platform.orgs import VM_ID, assign_candidate, device_candidate, find_org
from agent_platform.reader import newest_events, scope_events, scope_pages, scope_seq
from agent_platform.sessions import binding_of, runtime_seconds, search_text
from agent_platform.taskkeys import Keys
from agent_platform.waiting import annotate
from agent_platform.weblinks import linked, of_task, task_url
from agent_platform.workvm import latest_runs
from agent_runner.crypto.attachment import MAX_ATTACHMENTS
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.telegram.forms import CHANNELS

PROMPT_MAX = 65536
TITLE_MAX = 80
FOLLOW_POLL_S = 2.0
FOLLOW_WAIT_MAX_S = 600
# `task wait`: seconds (default and limit), the states in which a task no longer works, the length of the answer
WAIT_DEFAULT_S = 600
WAIT_MAX_S = 3600
SETTLED = ("idle", "closed", "failed", "waiting")
WAITING_FOR_ANSWER = ("idle", "waiting")
"""Settled states in which a prompt in the task's queue still starts work (`task_wait`)."""
ASKED_ACTIONS = ("answer", "approve")
"""`next_action`s of an attention record that waits for a person's answer (`asks_person`): the task's open question or
approval."""
MODEL_STOPS = (
    "model_rate_limit",
    "model_overloaded",
    "model_server_error",
    "model_authentication_failed",
    "model_billing_error",
)
"""`state_reason`s of an `idle` task whose newest turn the model provider refused (`provider_stop`, ADR-4581; the hub's
`agent_hub.sessions.derive.MODEL_STOP_REASONS`, a test holds the two together)."""
MODEL_ACCESS_STOP = "model_access_unavailable"
"""`state_reason` of a `failed` task whose session got no model access at its start (`provider_stop`)."""
GITHUB_WAIT = "github_wait"
"""The attention reason of a task whose operation waits for the GitHub quota and is checked again by itself."""
MODEL_RETRY = "model_retry"
"""The attention reason of a task whose refused turn the platform continues by itself at the record's `wait_until`."""
MODEL_REFUSED = "model_refused"
"""The attention reason of a task of whose refused turn no continuation is known (`diagnose`)."""
QUOTA_WAIT = "quota_wait"
"""The attention reason of a task whose session waits for model quota until the record's `wait_until`
(`provider_stop`)."""
QUOTA_CHOICE = "quota_choice"
"""The same wait while the task's owner may choose another access before its end; it ends by itself all the same."""
PULLS_UNHEARD = "pulls_unheard"
"""The attention reason of a task whose computer takes no notice of the hub: nobody knows whether its agent goes on."""
CREDIT_STOP = "model_billing_error"
"""The one of `MODEL_STOPS` no wait for quota ends: a person adds credit."""
ACCESS_MISSING = "model_access_missing"
"""The attention reason of an `idle` task of which a subagent waits for a model access that does not exist
(`provider_stop`, `diagnose`)."""
ANSWER_GRACE_S = 300
"""`task wait`: how long a task that waits after a turn is waited for its main session's output of that turn, which can
reach the hub after the session's state (`turn_ended`)."""
TURN_GOES_ON = ("tool_use", "pause_turn")
"""`stop_reason`s of a `session.output` after which the model's turn goes on (the guest records the model's stop
reason with each assistant message, `agent_guest.transcript`; a message without one counts as final, as an older guest
writes it)."""
NO_FINAL_STATES = ("stopped", "suspended", "failed")
"""States of a main session from which no final message of its turn can come any more: the wait does not hold."""
TURN_PAGE = 100
TURN_PAGES = 5
"""`turn_ended`: the main session's events read per request, and at most this many requests per poll."""
ANSWER_MAX = 4000
# HOT-29: the newest chat events `task show` reads without `--limit`; the outputs read per page for the answer
SHOW_DEFAULT = 200
OUTPUT_PAGE = 20
PULL_URL = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/pull/[0-9]+")
STATES = ("open", "closed")
# `task list`: at most this many tasks; `open` pages through at most OPEN_PAGES pages of the hub.
LIST_LIMIT = 50
OPEN_PAGES = 10
DECISIONS = {"approve": "Approved.", "decline": "Declined."}
CHAT_KINDS = (
    "prompt",
    "session.output",
    "session.tool",
    "session.file",
    "session.hook",
    "session.status",
    "session.error",
    "operation.params",
    "operation.result",
    "workvm.run",
    "workvm.state",
)
_WHITESPACE = "\t\n\x0b\x0c\r \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000"
_LINE_BREAK = re.compile("\r\n|[\n\r\x0b\x0c\x85\u2028\u2029]")
_SPACES = re.compile(f"[{_WHITESPACE}]+")


def derive_title(prompt: str) -> str:
    """The title of a task from its first prompt (`contracts/tasks/title.json`)."""
    for line in _LINE_BREAK.split(prompt):
        text = _SPACES.sub(" ", line)
        text = text[1:] if text.startswith(" ") else text
        text = text[:-1] if text.endswith(" ") else text
        if text:
            return text if len(text) <= TITLE_MAX else text[: TITLE_MAX - 1] + "…"
    return ""


def checked_prompt(text: str) -> str:
    if not 1 <= len(text) <= PROMPT_MAX or not text.strip():
        raise PlatformError("invalid_argument")
    return text


def answer_text(decision: str | None, text: str | None) -> str:
    """The prompt text: the text itself, or for `decision` (`approve`/`decline`) its first line plus the comment."""
    if decision is None:
        if text is None:
            raise PlatformError("invalid_argument")
        return text
    first = DECISIONS[decision]
    return first if text is None or not text.strip() else f"{first}\n\n{text}"


def _id(value: str) -> str:
    if not is_uuid7(value):
        raise PlatformError("invalid_argument")
    return value


def _seal(
    account: Account, place: tuple[str, str, str], kind: str, body: dict[str, object], event_id: str | None = None
) -> dict[str, object]:
    """One event of `kind` for the task `place` = (org, workgroup, task), sealed and signed (`eventio.seal`; `event_id`
    as there)."""
    org, wg, task = place
    return seal(account, org, (WG, wg), kind, body, event_id=event_id, wg=wg, task=task)


AUTOMATIC = "automatic"
"""`placement` of `POST /v1/tasks` for `task create --auto`: the platform chooses (the same as no choice since a
workgroup has no default device, rule E-78; ADR-075 addendum E-58)."""


def _placement(device: str | None, vm: str | None, auto: bool = False) -> dict[str, str] | str | None:
    if device is None:
        if vm is not None:
            raise PlatformError("invalid_argument")
        return AUTOMATIC if auto else None
    if not is_uuid7(device) or (vm is not None and not VM_ID.fullmatch(vm)):
        raise PlatformError("invalid_argument")
    return {"device_id": device} if vm is None else {"device_id": device, "vm_id": vm}


def ensure_device(account: Account, org: str, wg: str) -> str | None:
    """Rule E-05 (ADR-079 section 4): an admin's task in a workgroup without an assigned device first assigns the first
    certified platform candidate, as the web client does before sending (`ensureDevice`); the device, or None when one
    is assigned already, the user is no admin or none can be assigned (the task then waits and the admins are asked).
    A device the hub marks retired (ADR-1006) counts as none: it never takes a session again. Why none can be assigned
    stands in `not_read` of the answer: no write was refused, and the task waits for a device by design. A refused
    assignment is a refused write and raises."""
    state = account.org_log(org).state
    if not state.is_admin(account.user_id):
        return None
    assigned = {principal for principal in state.principals if state.assigned(principal, wg)}
    if assigned and assigned - retired_devices(account, org):
        return None
    try:
        found = device_candidate(account, wg)
    except PlatformError as error:
        # nothing to assign: no candidate, no platform access, or no platform log yet (the hub has none: `not_found`)
        denied = error.code == "no_device" or error.fields.get("reason") == "platform_access_denied"
        if not denied and error.fields.get("hub_error") != "not_found":
            raise
        refusals.not_read("assigned_device", error, wg_id=wg)
        return None
    return str(assign_candidate(account, wg, *found)["device_id"])


def task_create(
    account: Account,
    wg: str,
    text: str | None,
    device: str | None = None,
    vm: str | None = None,
    *,
    auto: bool = False,
    github_identity: str | None = None,
    title: str | None = None,
    analysis: dict[str, str] | None = None,
    modes: list[str] | None = None,
    task: str | None = None,
    model_id: str | None = None,
    blobs: list[attachments.Blob] | None = None,
    handling: str | None = None,
    optional_mode: str | None = None,
    todos: list[str] | None = None,
    release_review: dict[str, object] | None = None,
    early_compaction: bool = True,
) -> dict[str, Any]:
    """A new task with its first prompt in workgroup `wg` (with the files in memory `blobs` attached to that prompt -
    `attached`, ADR-908: the files the user sent the hosted orchestrator; sealed first, uploaded and committed before
    the task is sent, so the first prompt never names an object the hub does not hold) (on the chosen device and VM and
    with the chosen GitHub
    identity, working modes and model, if any - `model_id` None: the person's default, ADR-641; the answer names it;
    without a device choice an admin's workgroup without a device gets one first,
    `ensure_device`). A device is a platform operator's preference (rule E-78; anyone else gets
    `placement_forbidden`). `auto` names "automatic" instead of a device: the platform chooses (only without a device:
    the command line refuses both together). `title` replaces the title derived
    from the prompt and `analysis` makes it an analysis task
    (`agent_platform.optimize`, ADR-097 section 1). `task` is the task ID to use (a new one by default), so that a
    caller can look the task up after a lost answer before it sends it again (`window new`, ADR-484); the hub refuses
    a second, newly sealed creation under a known ID (`id_conflict`). Without a `text` the main session starts without
    a first prompt (`start`, KONZEPT E-56: the window, where the person types to the agent); `title` names such a
    task and it is no analysis (`invalid_argument` otherwise). `handling` (ADR-1012, checked by the caller with
    `handling.chosen`) is sent as the task's handling and named in the answer; None sends none (the organization's
    default applies). `optional_mode` names a mode of `modes` that only a default named
    (`agent_platform.coordinatordefault`): when the hub refuses it for an agent that acts as a platform session
    (`mode_needs_instruction`), the same request - its task ID, its sealed events, its files sealed, uploaded and
    committed once before it - is sent once more without that mode, and the answer names the modes sent. `todos` (the
    texts `ordertodos.chosen` checked, with the hub's switch `task_todos`) are sealed once as the task's first to-dos
    and sent as `todos` with the task, so every send of the body names the same events (`agent_platform.ordertodos`);
    the answer names each to-do with its text's event. `release_review` makes the task a review of a release: the
    values the hub answered for it, sent as they are (`agent_platform.release_reviews`). `early_compaction` False
    switches the earlier compaction off for the task's sessions (ADR-5798), sent and named in the answer; True, the
    default of the hub, is not sent."""
    org = find_org(account, _id(wg))
    prompt = None if text is None else checked_prompt(text)
    if prompt is not None:
        fixed = derive_title(prompt) if title is None else title
    elif title is None or analysis is not None or blobs:  # files go with the first prompt: none without one
        raise PlatformError("invalid_argument")
    else:
        fixed = title
    placement = _placement(device, vm, auto)
    chosen: dict[str, object] = {} if github_identity is None else {"github_identity": _id(github_identity)}
    if modes:
        chosen["modes"] = mode_names(modes)
    if handling is not None:
        chosen["handling"] = handling
    chosen.update({} if early_compaction else {"early_compaction": False})
    model = model_choice(model_id)
    task = uuid7() if task is None else _id(task)  # checked like every argument before anything is written
    sealed = _sealed_files(account, (org, wg), None, blobs)
    assigned = ensure_device(account, org, wg) if device is None else None
    events = [_seal(account, (org, wg, task), "task.meta", {"title": fixed})]
    if prompt is not None:
        refs = [ref for ref, _object, _chunks in sealed]
        events.append(_seal(account, (org, wg, task), "prompt", {"attachments": refs, "text": prompt}))
    ordered = ordertodos.sealed(account, (org, wg, task), todos)  # sealed once: every send names the same events
    attachments.send(account, wg, sealed)
    body: dict[str, object] = {"task_id": task, "wg_id": wg, "events": events, **chosen, **ordertodos.field(ordered)}
    if prompt is None:
        body["start"] = True
    if model is not None:
        body["model_id"] = model
    if placement is not None:
        body["placement"] = placement
    if analysis is not None:
        body["analysis"] = analysis
    body.update({} if release_review is None else {"release_review": release_review})
    try:
        answer = _posted(account, body, chosen, optional_mode)
    except PlatformError as error:
        if error.fields.get("hub_error") == "no_device":
            raise PlatformError("no_device") from None
        failed = handling_refusal(model_refusal(refusal(error)))
        # the ID the send used: when its answer was lost the task may exist, and `task create --id` with it never
        # creates a second one (`existing_task`)
        failed.fields.setdefault("task_id", task)
        raise failed from None
    session = answer.get("session")
    return {
        "org_id": org,
        "wg_id": wg,
        "task_id": task,
        "url": task_url(account, org, task),
        "title": fixed,
        "session_id": session.get("session_id") if isinstance(session, dict) else None,
        "placement": placement,
        "model_id": model,
        **chosen,
        "assigned_device": assigned,
        **ordertodos.answer(ordered),
    }


def existing_task(account: Account, wg: str, task: str) -> dict[str, Any]:
    """`task create --id` / `task capture --id` whose new sealing the hub refused with `id_conflict` (an earlier attempt
    created the task, its answer was lost): the task when it is in `wg` (`existing` true, nothing was sent again), else
    the refusal."""
    row = _task_row(account, task)
    if row["wg_id"] != wg:
        raise PlatformError("hub_refused", hub_error="id_conflict", status=409, task_id=task)
    org = find_org(account, wg)
    return {
        "org_id": org,
        "wg_id": wg,
        "task_id": task,
        "url": task_url(account, org, task),
        "state": row.get("state"),
        "session_id": row.get("main_session_id"),
        "existing": True,
    }


def task_answer(account: Account, task: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/tasks/{segment(_id(task))}")
    row = answer.get("task")
    if not isinstance(row, dict) or row.get("task_id") != task or not is_uuid7(str(row.get("wg_id"))):
        raise PlatformError("hub_refused", reason="response_invalid")
    return answer


def _task_row(account: Account, task: str) -> dict[str, Any]:
    return cast(dict[str, Any], task_answer(account, task)["task"])


def _main_item(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The entry `{session, usage, transitions}` of the task's main session (`main_session_id` among `sessions`), None
    without one."""
    wanted = answer["task"].get("main_session_id")
    sessions = answer.get("sessions")
    for item in sessions if isinstance(sessions, list) else []:
        session = item.get("session") if isinstance(item, dict) else None
        if isinstance(session, dict) and wanted is not None and session.get("session_id") == wanted:
            return cast(dict[str, Any], item)
    return None


def _main_row(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The row of the task's main session (`_main_item`), None without one."""
    item = _main_item(answer)
    return None if item is None else cast(dict[str, Any], item["session"])


def main_session(answer: dict[str, Any]) -> dict[str, Any] | None:
    """Device, VM, state, the hub's `running`, the model it runs on (`model_id`, ADR-641) and its binding (`binding`,
    `sessions.binding_of`, ADR-791) of the task's main session (`main_session_id` among `sessions`), None without
    one; `combination_detail` only while the hub names the missing part of the task's combination (ADR-1027)."""
    session = _main_row(answer)
    if session is None:
        return None
    keys = ("session_id", "state", "running", "device_id", "vm_id")
    found = {key: session.get(key) for key in keys}
    shown = {**found, "model_id": model_of(session.get("model_id")), "binding": binding_of(session)}
    # ADR-4759: what the session does, as the hub stored it (an older hub sends none)
    if isinstance(session.get("meaning"), dict):
        shown["meaning"] = session["meaning"]
    # ADR-1027 section 6: the missing part of the task's combination, as the hub names it (only while it is missing)
    detail = session.get("combination_detail")
    if isinstance(detail, str):
        shown["combination_detail"] = detail
    return shown


def _time(value: object) -> str | None:
    try:
        parse_time(value)
    except CryptoError:
        return None
    return cast(str, value)


def device_failure(session: dict[str, Any] | None) -> dict[str, Any] | None:
    """The device failure the main session's row reports (module docstring), None when it reports none."""
    if session is None:
        return None
    # the hub sends `interrupted_at` null once the session ended (contracts/changes/TASK-SESSION-FACTS.md)
    since = _time(session.get("interrupted_at"))
    origin = session.get("failover_of") if is_uuid7(session.get("failover_of")) else None
    if since is None and origin is None:
        return None
    notes = []
    if since is not None:
        notes.append(
            f"interrupted since {since}: the device failed; the task continues on another device as soon as one is"
            " free, or there once the device is back"
        )
    if origin is not None and session.get("cut") is True:
        # ADR-631 section 6 step 4: a move, not a device failure - the cut turn is repeated on a device with room
        notes.append(f"moved to a device with room; its cut turn continues there (from session {origin})")
    elif origin is not None and session.get("model_outdated") is True:
        # ADR-641 section 2 as amended: no device failure - the start waited on a device without the chosen model
        notes.append(f"continued on a device that runs the task's chosen model (from session {origin})")
    elif origin is not None and session.get("runner_not_updated") is True:
        # no device failure: the session rested on a device whose runner stayed below the minimum after a release
        notes.append(f"continued after a release on an updated device (from session {origin})")
    elif origin is not None:
        notes.append(f"continued after a device failure (from session {origin})")
    return {"interrupted_since": since, "continued_from": origin, "text": "; ".join(notes)}


def waiting_reason(row: dict[str, Any]) -> str | None:
    """The reason a `scheduling` task waits (a code of `diagnose.WAITING`; anything else is `task_waiting`)."""
    if row.get("state") != "scheduling":
        return None
    reason = row.get("state_reason")
    return reason if isinstance(reason, str) and reason in WAITING else "task_waiting"


def record_field(row: dict[str, Any], record: object, name: str) -> str | None:
    """A field the hub derives on the task's attention record (`agent_state`, `reason`, `next_action`;
    contracts/changes/ATTENTION-STATE.md): the web shows the same value. None without a usable
    record (none yet, another task's) or without the field (an older hub)."""
    if isinstance(record, dict) and record.get("task_id") == row.get("task_id"):
        value = record.get(name)
        if isinstance(value, str):
            return value
    return None


def standstill(row: dict[str, Any], record: object) -> dict[str, str | None]:
    """Since when the task is in the state its record names, since when nothing of it has worked, when it goes on by
    itself and what the hub does next (ADR-4783), as the hub stores them; the tool computes none of them."""
    return {
        "agent_since": record_field(row, record, "since"),
        "stands_since": record_field(row, record, "stands_since"),
        "wait_until": record_field(row, record, "wait_until"),
        "hub_next": record_field(row, record, "hub_next"),
    }


def _stop_unknown(answer: dict[str, Any], reason: object, *, continues: bool) -> bool:
    """Whether nobody knows if the turn refused for `reason` goes on (KONZEPT E-106 point 4): the computer it depends on
    is silent (`hub_next` `unknown`, `PULLS_UNHEARD` from a hub before that field). Two stops are known to stand all the
    same: one for want of credit that nothing else continues, and a wait for an access that does not exist."""
    named = record_field(answer["task"], answer.get("attention"), "reason")
    if named == ACCESS_MISSING or (reason == CREDIT_STOP and not continues):
        return False
    return hub_next(answer) == "unknown" or named == PULLS_UNHEARD


def _subagent_stop(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The stop of an open task whose own row names none although its record says that a turn was refused, which is a
    subagent's: `reason` the class of `_stop_class` (null when no session or not one alone names it), `at` the record's
    `since`, else the task's `state_at`, the times as in `provider_stop`. None without such a record."""
    row, record = answer["task"], answer.get("attention")
    named = record_field(row, record, "reason")
    if row.get("state") in ("closed", "failed") or named not in (MODEL_RETRY, MODEL_REFUSED):
        return None
    until = record_field(row, record, "wait_until") if named == MODEL_RETRY else None
    due = answer.get("retry_at")
    retry = until if until is not None else due if isinstance(due, str) else None
    refusal = _stop_class(answer, continued=named == MODEL_RETRY)
    unknown = _stop_unknown(answer, refusal, continues=retry is not None)
    return {
        "reason": refusal,
        "at": record_field(row, record, "since") or row.get("state_at"),
        "retry_at": None if unknown else retry,
        "continues": None if unknown else retry is not None,
    }


def provider_stop(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The stop of a task whose model provider refused the request (ADR-4581), None for every other task: `reason` (one
    of `MODEL_STOPS` on an `idle` task or one that is `pending` for its continuation alone, `MODEL_ACCESS_STOP` on a
    `failed` one; null when the row of the task names none and no class is clear, `_stop_class`), `at` (the time of the
    stop, the task's `state_at`; of a subagent's the record's `since` first, `_subagent_stop`), `retry_at` (when the
    platform continues the turn by itself: the `wait_until` of the attention record `model_retry`, and else the task's
    `retry_at`, which the hub serves whichever record wins; null when nothing continues it) and `continues`
    (whether something of the task still goes on by itself, the continuation or a wait of the category `pending`). A
    task that waits for nothing but the continuation is `pending` with the reason `model_retry` (ADR-4759), from an
    older hub `idle` with the class of its stop; one of which another part waits is `pending` for that part and names
    no stop.

    A record that outranks `blocked/model_retry` in the hub's rules (a quota wait of an operation in `blocked`, an
    operation that waits for a person) carries no time of the continuation: the answer's `retry_at` is that time,
    apart from the record. Without one, as from a hub before that field, a quota wait with a known end goes on then: the
    session got an access that waits for quota, and the turn goes on with it (never after `CREDIT_STOP`), also while its
    owner may choose another access before that (`QUOTA_CHOICE`).

    `continues` is None, without a time, while nobody knows whether the turn goes on (`_stop_unknown`): that is neither
    a continuation nor a standstill, so `task wait` goes on and `diagnose` names the silent computer.

    `task show`, `task wait` and `diagnose` all take their answer from here, so none of them decides it again."""
    row = answer["task"]
    state, reason = row.get("state"), row.get("state_reason")
    refused = state == "idle" and reason in MODEL_STOPS
    if state == "pending" and reason == MODEL_RETRY:
        refused, reason = True, _stop_class(answer, continued=True)
    if not refused and not (state == "failed" and reason == MODEL_ACCESS_STOP):
        return _subagent_stop(answer)
    record = answer.get("attention")
    retry, continues = None, False
    if refused:
        due = answer.get("retry_at")  # absent from a hub before the field: then the record alone decides, as before
        retry = due if isinstance(due, str) else None
        continues = retry is not None
    if refused and isinstance(record, dict) and record.get("task_id") == row.get("task_id"):
        # the record of a stopped task names a wait while something goes on by itself: the continuation of the turn
        # (`model_retry`, with its time) or, from a hub before ADR-4759, which left such a task `idle`, a wait that
        # comes before it, such as a GitHub quota wait of an operation, in the category `working`
        waits = record_field(row, record, "reason")
        if waits == MODEL_RETRY:
            until = record.get("wait_until")
            retry = until if isinstance(until, str) else retry
            continues = retry is not None
        elif record.get("category") in ("pending", "working"):
            continues = True
        elif waits in (QUOTA_WAIT, QUOTA_CHOICE) and not continues and reason != CREDIT_STOP:
            retry = record_field(row, record, "wait_until")
            continues = retry is not None
        elif waits == ACCESS_MISSING:  # no try is made before an access exists, whatever time was named before
            retry, continues = None, False
    if refused and _stop_unknown(answer, reason, continues=continues):
        return {"reason": reason, "at": row.get("state_at"), "retry_at": None, "continues": None}
    return {"reason": reason, "at": row.get("state_at"), "retry_at": retry, "continues": continues}


def _stop_class(answer: dict[str, Any], *, continued: bool) -> str | None:
    """The class of a stop the row of the task does not name, null when it is not clear. A session's class is the one
    its row carries, and the main session's also `main_stop`. Behind a continuation (`continued`) it is the class of the
    sessions the task's waits name for `MODEL_RETRY`, never that of a sibling; without such a wait, as from an older
    hub, of every session whose stop the platform continues, so never `CREDIT_STOP`. Sessions of different classes
    leave it open which one the one time of the task belongs to."""
    row, rows = answer["task"], [item.get("session") for item in _objects(answer.get("sessions"))]
    named = [(session.get("session_id"), session.get("state_reason")) for session in rows if isinstance(session, dict)]
    named.append((row.get("main_session_id"), answer.get("main_stop")))
    stops = [(session, reason) for session, reason in named if reason in MODEL_STOPS]
    waits = _objects(row.get("waits")) if continued else []
    waiting = {wait.get("session_id") for wait in waits if wait.get("cause") == MODEL_RETRY}
    if waiting:
        classes = {dict(stops).get(session) for session in waiting}
    else:
        classes = {reason for _session, reason in stops if not (continued and reason == CREDIT_STOP)}
    return classes.pop() if len(classes) == 1 else None


def main_refused(answer: dict[str, Any]) -> bool:
    """Whether the last turn of the task's main session ended because the model provider refused the request. The hub
    says so itself, as `main_stop` of the task answer: the class of the refusal, or null (`agent_hub.tasks.read`,
    ADR-4581 section 2). It reads the session's whole history, whatever reason the session row names, so the answer
    depends neither on a pause or a wake that names its own reason on the row nor on the newest 100 transitions the hub
    serves of a session. An answer that carries the field is decided by it alone.

    Only an answer of a hub before that field is read as before: the row of the main session decides when it carries
    the stop, and else the newest of the served transitions that is `working` or an `idle` with a stop, as the hub
    reads it for the task (`agent_hub.sessions.derive.model_stop_sql`). Against such a hub a stop older than the served
    transitions is not seen while the row does not name it. For a main session that rests so (`idle`, a row written
    before the hub kept the stop on it) `task wait` then waits the grace of the turn's final message
    (`ANSWER_GRACE_S`) and answers `timed_out` true; a suspended one never holds the wait (`NO_FINAL_STATES`)."""
    if "main_stop" in answer:
        return answer["main_stop"] in MODEL_STOPS
    item = _main_item(answer)
    if item is None:
        return False
    if item["session"].get("state_reason") in MODEL_STOPS:
        return True
    moves = item.get("transitions")
    for move in reversed(moves if isinstance(moves, list) else []):
        if not isinstance(move, dict):
            continue
        if move.get("state") == "working":
            return False
        if move.get("state") == "idle" and move.get("reason") in MODEL_STOPS:
            return True
    return False


def task_prompt(
    account: Account,
    task: str,
    text: str,
    files: list[str] | None = None,
    blobs: list[attachments.Blob] | None = None,
) -> dict[str, Any]:
    """A further prompt to the task's session, with the given files attached (`agent_platform.attachments`) and the
    files in memory `blobs` (`attached`: attachments of other prompts passed on, ADR-908). Every file and the prompt
    are sealed first, so a refusal on this computer leaves nothing at the hub; then the files are uploaded and
    committed, and only then the prompt names them."""
    return send_prompt(account, task, text, files, blobs=blobs)[1]


MODE_REFUSED = "mode_needs_instruction"
"""The hub's refusal of a mode chosen by an agent that acts as a platform session (ADR-098 section 3)."""


def _posted(account: Account, body: dict[str, object], chosen: dict[str, object], optional: str | None) -> Any:
    """`POST /v1/tasks` with `body`; on the hub's `mode_needs_instruction` once more without `optional`, a mode only
    a default named (`task_create`): the same request, nothing sealed or uploaded again. `chosen` follows the modes
    sent, for the answer; the mode left out is named in `refused`, the task then exists without it."""
    try:
        return account.call("POST", "/v1/tasks", body)
    except PlatformError as error:
        named = cast(list[str], chosen.get("modes") or [])
        if optional is None or optional not in named or error.fields.get("hub_error") != MODE_REFUSED:
            raise
        refusals.refuse("mode", error, mode=optional)
    rest = [name for name in named if name != optional]
    for holder in (body, chosen):
        if rest:
            holder["modes"] = rest
        else:
            holder.pop("modes", None)
    return account.call("POST", "/v1/tasks", body)


def _sealed_files(
    account: Account, place: tuple[str, str], files: list[str] | None, blobs: list[attachments.Blob] | None
) -> list[attachments.Sealed]:
    """The files of the paths `files` and the files in memory `blobs`, sealed for workgroup `place` = (org, wg) - at
    most `MAX_ATTACHMENTS` together, all of them before anything is sent."""
    org, wg = place
    paths, held = files or [], blobs or []
    if len(paths) + len(held) > MAX_ATTACHMENTS:
        raise PlatformError("invalid_argument", reason="too_many_files")
    sealed = attachments.seal(account, org, wg, paths) if paths else []
    return sealed + (attachments.seal_blobs(account, org, wg, held) if held else [])


def send_prompt(
    account: Account,
    task: str,
    text: str,
    files: list[str] | None = None,
    *,
    channel: str | None = None,
    event_id: str | None = None,
    blobs: list[attachments.Blob] | None = None,
) -> tuple[str, dict[str, Any]]:
    """`task_prompt` with the ID of the prompt event it sent, the body's `channel` (`CHANNELS`, None for none; a prompt
    with one goes with `running_only`, so it never starts a main session or reopens the task) and the event's ID
    (`eventio.seal`; None: a new one)."""
    if channel is not None and channel not in CHANNELS:
        raise PlatformError("invalid_argument")
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    prompt = checked_prompt(text)
    sealed = _sealed_files(account, (org, wg), files, blobs)
    refs = [ref for ref, _object, _chunks in sealed]
    body: dict[str, object] = {"attachments": refs, "text": prompt}
    if channel is not None:
        body["channel"] = channel
    event = _seal(account, (org, wg, task), "prompt", body, event_id)
    attachments.send(account, wg, sealed)
    request: dict[str, object] = {"event": event}
    if channel is not None:
        # a prompt of a channel (a Telegram text) never starts a main session or reopens the task: the hub refuses it
        # under the task's locks (`409 orchestrator_unavailable`, reason `not_running`; ADR-706)
        request["running_only"] = True
    answer = account.call("POST", f"/v1/tasks/{segment(task)}/prompts", request)
    found = {
        "task_id": task,
        "url": task_url(account, org, task),
        "scope_seq": answer.get("scope_seq"),
        "session_id": answer.get("session_id"),
    }
    listed = [{key: ref[key] for key in ("object", "name", "type", "bytes")} for ref in refs]
    return str(cast(dict[str, Any], event["header"])["id"]), {**found, "attachments": listed}


def task_attachment(account: Account, task: str, object_id: str, output: str) -> dict[str, Any]:
    """A file attached to one of the task's prompts (verified with the prompt), written to `output`."""
    row = _task_row(account, _id(task))
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    prompts, _skipped = _opened(
        account, (org, wg, task), scope_events(account, wg, {"kinds": "prompt", "task": task}), account.keys(org)
    )
    # a verified prompt body names its attachments with checked references (a locked event has no body)
    refs = [ref for event in prompts for ref in event.get("body", {}).get("attachments", [])]
    for ref in refs:
        if ref.get("object") == _id(object_id):
            return {
                "task_id": task,
                "url": task_url(account, org, task),
                **attachments.download(account, (org, wg), ref, output),
            }
    raise PlatformError("not_found")


ATTACH_RE = re.compile(
    r"(?:(?P<task>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):)?"
    r"(?:[^:]*/)?(?P<event>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"/(?P<number>[1-9][0-9]?)(?:-[^/]*)?"
)
"""`--attach REF` (ADR-908): a file attached to a prompt, named as the agent of the receiving session sees it -
`attachments/<event id>/<n>-<name>` of its workspace (`agent_runner.prompts.attachments.with_note`), also with a leading
directory, or just `<event id>/<n>` - optionally after `<task id>:`, the task whose prompt it is; without a task the
user's hosted orchestrator's own task (`GET /v1/me/orchestrator`), whose prompts carry the files the user sent it over
Telegram."""


def _orchestrator_task(account: Account) -> str:
    """The task of the user's hosted orchestrator (`invalid_argument` `attach_task_unknown` when the user has none)."""
    answer = account.call("GET", "/v1/me/orchestrator")
    found = answer.get("orchestrator") if isinstance(answer, dict) else None
    task = found.get("task_id") if isinstance(found, dict) else None
    if not isinstance(task, str) or not is_uuid7(task):
        raise PlatformError("invalid_argument", reason="attach_task_unknown")
    return task


def attached(account: Account, references: list[str]) -> list[attachments.Blob]:
    """The files `--attach` names (`ATTACH_RE`), opened in memory from the prompts that carry them: each prompt is
    verified as the reader verifies it, and each file's chunks against that prompt's reference
    (`attachments.opened`), so only a file the user may read and some author signed is passed on. A reference of
    another form, or one that names no attachment of a readable prompt of that task, is `invalid_argument`
    (`attach_invalid`, `attach_not_found`); at most `MAX_ATTACHMENTS`. Nothing is read from this computer's files: in
    session mode the tool runs as the account that holds the agent's keys, so the hosted orchestrator passes on only
    files that reached it as attachments (`relay.refused_in_session` refuses `--file` there)."""
    if len(references) > MAX_ATTACHMENTS:
        raise PlatformError("invalid_argument", reason="too_many_files")
    blobs: list[attachments.Blob] = []
    places: dict[str, tuple[str, str]] = {}
    found: dict[tuple[str, str], dict[str, Any] | None] = {}
    default: str | None = None
    for reference in references:
        match = ATTACH_RE.fullmatch(reference)
        if match is None:
            raise PlatformError("invalid_argument", reason="attach_invalid", file=reference)
        task = match["task"]
        if task is None:
            default = _orchestrator_task(account) if default is None else default
            task = default
        if task not in places:
            wg = str(_task_row(account, task)["wg_id"])
            places[task] = (find_org(account, wg), wg)
        org, wg = places[task]
        if (task, match["event"]) not in found:
            found[(task, match["event"])] = _prompt_event(account, (org, wg, task), match["event"])
        ref = _attachment_ref(found[(task, match["event"])], int(match["number"]))
        if ref is None:
            raise PlatformError("invalid_argument", reason="attach_not_found", file=reference)
        data = attachments.opened(account, (org, wg), ref)
        blobs.append(attachments.Blob(str(ref["name"]), str(ref["type"]), data, reference))
    return blobs


ATTACH_PAGE = 50
"""The prompts `attached` reads per page, newest first, while it looks for the one a reference names."""


def _prompt_event(account: Account, place: tuple[str, str, str], event_id: str) -> dict[str, Any] | None:
    """The verified prompt `event_id` of the task `place` = (org, wg, task), read from the newest page by page and no
    further than to it (a hosted orchestrator's task has a long chat, and the file it passes on is recent; HOT-29);
    None when no prompt of the task is that event."""
    org, wg, task = place
    ring = account.keys(org)
    before: int | None = None
    while True:
        tail = newest_events(account, wg, {"kinds": "prompt", "task": task}, ATTACH_PAGE, before)
        for event in _opened(account, place, tail.items, ring)[0]:
            if event.get("id") == event_id:
                return event
        if tail.next_before is None:
            return None
        before = tail.next_before


def _attachment_ref(event: dict[str, Any] | None, number: int) -> dict[str, Any] | None:
    """The `number`-th (from 1) attachment reference of the verified prompt `event`, else None (no such prompt, a
    locked one or fewer attachments)."""
    body = event.get("body") if event is not None else None
    refs = body.get("attachments") if isinstance(body, dict) else None
    if isinstance(refs, list) and number <= len(refs) and isinstance(refs[number - 1], dict):
        return cast(dict[str, Any], refs[number - 1])
    return None


QUEUE_FIELDS = ("event_id", "author_id", "via_agent", "state", "scope_seq", "received_at", "session_id", "device_id")
WITHDRAWAL_FIELDS = ("event_id", "state", "requested_at")
WITHDRAW_STATES = ("withdrawn", "withdrawing")


UNDELIVERED_TEXT = {
    "device_offline": "the session's device is offline",
    "session_held": "the session holds its instructions on purpose (a model-quota wait or a credit or budget stop)",
    "session_working": "another turn of the session is still running",
    "session_paused": "the session is paused and has not been resumed",
    "session_starting": "the session is still starting",
    "not_taken": "the session waits for input, but its device has not delivered the instruction",
    "session_ending": "the session is stopping; the next session of the task takes the instruction",
}


def _objects(value: object) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def undelivered(value: object) -> dict[str, str] | None:
    """The `undelivered` mark of a queued prompt with its reason as a sentence; None when absent or malformed."""
    if not isinstance(value, dict):
        return None
    since, reason = value.get("since"), value.get("reason")
    if not isinstance(since, str) or reason not in UNDELIVERED_TEXT:
        return None
    return {"since": since, "reason": reason, "text": f"Not delivered since {since}: {UNDELIVERED_TEXT[reason]}."}


def task_queue(account: Account, task: str) -> dict[str, Any]:
    """`task queue`: `queued` with the task's link (`weblinks.of_task`)."""
    queue = queued(account, task)
    return {"task_id": task, **of_task(account, task), "prompts": queue["prompts"], "withdrawals": queue["withdrawals"]}


def queued(account: Account, task: str) -> dict[str, Any]:
    """The task's waiting prompts in delivery order and its withdrawals (module docstring)."""
    answer = account.call("GET", f"/v1/tasks/{segment(_id(task))}/queue")
    if not isinstance(answer.get("prompts"), list):
        raise PlatformError("hub_refused", reason="response_invalid")
    prompts = [
        {
            "position": position,
            **{key: row.get(key) for key in QUEUE_FIELDS},
            "undelivered": undelivered(row.get("undelivered")),
        }
        for position, row in enumerate(_objects(answer["prompts"]), start=1)
    ]
    withdrawals = [{key: row.get(key) for key in WITHDRAWAL_FIELDS} for row in _objects(answer.get("withdrawals"))]
    return {"task_id": task, "prompts": prompts, "withdrawals": withdrawals}


def prompt_withdraw(account: Account, task: str, event: str) -> dict[str, Any]:
    """Withdraws the waiting prompt `event` of the task (only its author may); the task's row is read first, for the
    link of the answer, so a failed read sends nothing."""
    path = f"/v1/tasks/{segment(_id(task))}/prompts/{segment(_id(event))}/withdraw"
    org = find_org(account, str(_task_row(account, task)["wg_id"]))
    state = account.call("POST", path, {}).get("state")
    if state not in WITHDRAW_STATES:
        raise PlatformError("hub_refused", reason="response_invalid")
    return {"task_id": task, "url": task_url(account, org, task), "event_id": event, "state": state}


def _open(account: Account, org: str, wg: str, item: object, ring: KeyRing) -> dict[str, Any] | None:
    """The verified event as `{id, seq, kind, author, ts, task, session, body|locked}` (`session`: the session that
    wrote it, null for a person's event), or None if it does not verify or belongs to another scope
    (`eventio.open_item`)."""
    opened = open_item(account, org, (WG, wg), item, ring=ring)
    if opened is None:
        return None
    found = {key: opened[key] for key in ("id", "seq", "kind", "author", "ts", "task", "session")}
    return {**found, "locked": True} if opened.get("locked") else {**found, "body": opened["body"]}


def open_verified(account: Account, org: str, wg: str, item: object) -> dict[str, Any] | None:
    """`_open` with the user's key ring of the org (the situation view of `agent_platform.attention`)."""
    return _open(account, org, wg, item, account.keys(org))


def _opened(
    account: Account, place: tuple[str, str, str], items: list[Any], ring: KeyRing
) -> tuple[list[dict[str, Any]], int]:
    """The items of the task `place` = (org, wg, task) opened and verified, and how many were left out."""
    org, wg, task = place
    events: list[dict[str, Any]] = []
    for item in items:
        opened = _open(account, org, wg, item, ring)
        if opened is not None and opened["task"] == task:
            events.append(opened)
    return events, len(items) - len(events)


def combination_of(row: dict[str, Any]) -> dict[str, Any]:
    """`combination` of `task show` (ADR-1027): the agent program, provider family, access kind and model the task is
    pinned to, as the hub answers it - only for a pinned task (the hub names none for another)."""
    found = row.get("combination")
    return {"combination": found} if isinstance(found, dict) else {}


def compaction_of(row: dict[str, Any]) -> dict[str, Any]:
    """`compaction` of `task show` (ADR-5798): the choice stored with the task (`chosen`) and whether its main session
    compacts earlier than its program does (`early`, at how many `tokens`, or the `reason` why not), as the hub
    answers it; nothing for an older hub."""
    found = row.get("compaction")
    return {"compaction": found} if isinstance(found, dict) else {}


GLANCE_KEYS = (
    "state",
    "state_since",
    "last_step",
    "waiting",
    "model_id",
    "subagents",
    "pulls",
    "pulls_total",
)
"""The fields of the hub's glance `task show` passes on (contracts/changes/TASK-GLANCE.md); the task row, its attention
record and usage are in `task show` already."""
GLANCE_WAIT = ("state_word", "wait")
"""What a hub of ADR-4759 names beside `state`: the word that tells a wait (`pending`) and an unknown task (`unknown`)
from a wait for a person, with the cause and the beginning; an older hub sends neither."""


def glance_of(account: Account, task: str) -> dict[str, Any] | None:
    """`glance` of `task show`: the task at a glance as the hub answers `GET /v1/tasks/{task}/glance` - the state word
    with since when, the last step, what it waits for, the model, the subagents and the task's pull requests of the core
    repositories with their state, reviews on the head, CI, merge state, revert and stages - passed on as answered.
    None from a hub whose feature `task_glance` is off (the route answers `404 not_found` for a task the caller reads);
    an answer without its fields is `hub_refused` `response_invalid`."""
    try:
        answer = account.call("GET", f"/v1/tasks/{segment(_id(task))}/glance")
    except PlatformError as error:
        if error.code == "hub_refused" and error.fields.get("hub_error") == "not_found":
            return None
        raise
    found = answer.get("glance")
    if not isinstance(found, dict) or any(key not in found for key in GLANCE_KEYS):
        raise PlatformError("hub_refused", reason="response_invalid")
    if not isinstance(found["pulls"], list):
        raise PlatformError("hub_refused", reason="response_invalid")
    return {key: found[key] for key in GLANCE_KEYS} | {key: found[key] for key in GLANCE_WAIT if key in found}


def task_show(account: Account, task: str, limit: int | None = None, before: int | None = None) -> dict[str, Any]:
    """The task row and its chat - the newest `limit` (default `SHOW_DEFAULT`) chat events below the position
    `before` (default: the newest), opened and verified, with `next_before` for the older ones - and where its main
    session runs. The chat is read from its end, so the length of a task does not matter (HOT-29). The placeholders of
    the events the hub's cleanup removed (`agent_platform.removed`) stand where their events stood, within the seqs the
    page shows."""
    count = SHOW_DEFAULT if limit is None else limit
    if count < 1 or (before is not None and before < 0):
        raise PlatformError("invalid_argument")
    answer = task_answer(account, task)
    row = cast(dict[str, Any], answer["task"])
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    ring = account.keys(org)
    named = name_events(account, wg, task)
    metas, unread = _opened(account, (org, wg, task), without_names(named), ring)
    tail = newest_events(account, wg, {"kinds": ",".join(CHAT_KINDS), "task": task}, count, before)
    events, skipped = _opened(account, (org, wg, task), tail.items, ring)
    titles = [e["body"].get("title") for e in metas if isinstance(e.get("body"), dict)]
    chat = latest_runs(events)
    keys = ("task_id", "org_id", "wg_id", "owner_id", "state", "state_reason", "created_at", "closed_at")
    agents = read_names(account, org, wg, task, items=named).agents
    sealed = tickets.newest_meta(metas).get(task, {})
    names = tickets.topics(account, org) if row.get("topic_id") else {}
    topic = row.get("topic_id")
    ticket = {
        **tickets.row_fields(row, names),
        **{name: sealed.get(name) or None for name in ("description", "github_org", "github_repo")},
        **tickets.custom_view(account, org, wg, task, str(topic) if topic else None),
    }
    return {
        "task": {
            **{key: row.get(key) for key in keys},
            "url": task_url(account, org, task),
            "model_id": model_of(row.get("model_id")),
            **Shown(account).of(row),
            **combination_of(row),
            **compaction_of(row),
            **agent_fields(agents, row),
            **Keys(account).of(org, row),
            **ticket,
        },
        "runtime_s": runtime_seconds(row, time.time()),
        "placement": row.get("placement"),
        "main_session": main_session(answer),
        "device_failure": device_failure(_main_row(answer)),
        **urgencyhold.task_hold(answer),
        "agent_state": record_field(row, answer.get("attention"), "agent_state"),
        "agent_reason": record_field(row, answer.get("attention"), "reason"),
        **({"pulls_unfinished": True} if unfinished_beside(answer) else {}),
        "next_action": record_field(row, answer.get("attention"), "next_action"),
        **standstill(row, answer.get("attention")),
        "stop": provider_stop(answer),
        "last_change": _time(row.get("last_change_at")),
        "state_at": _time(row.get("state_at")),
        "waits": waits_of(row),
        "waiting": waiting_reason(row),
        "waiting_action": row.get("waiting_action"),
        "pr_links": row.get("pr_links"),
        "pr_open": row.get("pr_open"),
        "glance": glance_of(account, task),
        "next": task_next(row, _main_row(answer), chosen_access(account, row)),
        **mode_view(account, org, row),
        "title": titles[-1] if titles else None,
        "events": removed.merged(
            annotate(account, (org, wg, task), chat, metas),
            removed.placeholders(account, wg, task, tail.next_before or 0, before),
        ),
        "next_before": tail.next_before,
        "unverified": unread + skipped,
    }


def titles(account: Account, org: str, wg: str, task: str | None = None) -> dict[str, str]:
    """The verified titles of the workgroup's tasks, of `task` alone when given (the newest `task.meta` of each task
    wins; one reader with the main agents' names, `agentnames.read_names`)."""
    return read_names(account, org, wg, task).titles


def _rows(account: Account, wg: str, query: dict[str, Any], extra: str = "") -> tuple[list[Any], Any]:
    """One page of the workgroup's tasks (newest first) and the hub's `next_before`; `extra` the ticket filters."""
    path = f"/v1/workgroups/{segment(wg)}/tasks?{urlencode({'limit': LIST_LIMIT, **query})}{extra}"
    answer = account.call("GET", path)
    rows = answer.get("tasks")
    if not isinstance(rows, list):
        raise PlatformError("hub_refused", reason="response_invalid")
    return rows, answer.get("next_before")


Refine = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]


def _scanned_rows(
    account: Account, wg: str, keep: Callable[[dict[str, Any]], bool], extra: str, refine: Refine | None = None
) -> tuple[list[Any], bool]:
    """The newest tasks `keep` (one row) and `refine` (the kept rows of one page) accept, paged here (at most
    `LIST_LIMIT` tasks from at most `OPEN_PAGES` pages). The flag is true when tasks were cut off or pages were left
    unread."""
    found: list[Any] = []
    query: dict[str, Any] = {}
    before: Any = None
    for _page in range(OPEN_PAGES):
        rows, before = _rows(account, wg, query, extra)
        kept = [row for row in rows if isinstance(row, dict) and keep(row)]
        found += kept if refine is None else refine(kept)
        if len(found) >= LIST_LIMIT or not isinstance(before, str):
            break
        query = {"before": before}
    return found[:LIST_LIMIT], len(found) > LIST_LIMIT or isinstance(before, str)


ORDERS = tickets.ORDERS


@dataclass(frozen=True)
class ListQuery:
    """What a task list asks for: the task state (`open`/`closed`), the ticket filters, the order and a title search
    (case-insensitive part of the verified title, applied here because titles are sealed)."""

    state: str | None = None
    filters: tickets.Filters | None = None
    order: str = "activity"
    search: str = ""

    def checked(self) -> ListQuery:
        if self.state not in (None, *STATES) or self.order not in ORDERS:
            raise PlatformError("invalid_argument")
        return self


def _listed(
    account: Account, org: str, wg: str, query: ListQuery, checker: stalled.Checker
) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
    """The task rows of one workgroup for `query` (at most `LIST_LIMIT`, in its order) with their titles, main agents,
    ticket fields and, for `--overview stalled` only, `stalled` (`checker`), whether rows were cut off or pages left
    unread, and what "not unique" could check."""
    wanted = query.filters or tickets.Filters()
    # the category alone: idle rows the checker finds stalled, in the list's order; any other list checks nothing
    only = wanted.overview == tickets.STALLED
    extra = tickets.list_query(account, org, query.filters) + f"&order={query.order}"
    meta = tickets.ticket_meta(account, org, wg) if wanted.sealed() else None
    custom = tickets.row_filter(account, org, query.filters, strict=True)
    values = customfields.Values(account, org, wg, bulk=True) if custom is not None else None
    named = read_names(account, org, wg)
    # the one rule of a title search (ADR-455 section 2, as `task overview` and the web): NFKC, lower case, trimmed
    needle = search_text(query.search)

    def keep(row: dict[str, Any]) -> bool:
        task = str(row.get("task_id"))
        is_open = query.state != "open" or row.get("state") != "closed"
        sealed = meta is None or wanted.matches(meta.get(task, {}))
        titled = is_open and sealed and needle in search_text(named.titles.get(task, ""))
        return titled and (not only or checker.of(org, wg, row) is not None)

    def refine(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return cast(tickets.RowFilter, custom).keep(account, org, rows, cast(customfields.Values, values))

    if query.state == "open" or meta is not None or custom is not None or needle or only:
        scan = extra + ("&state=closed" if query.state == "closed" else "&state=idle" if only else "")
        rows, truncated = _scanned_rows(account, wg, keep, scan, None if custom is None else refine)
    else:
        rows, before = _rows(account, wg, {"state": query.state} if query.state else {}, extra)
        truncated = isinstance(before, str)
    topic_names = tickets.topics(account, org) if any(isinstance(r, dict) and r.get("topic_id") for r in rows) else {}
    shown = Shown(account)
    keys = Keys(account)
    tasks = [
        {
            "task_id": row.get("task_id"),
            **linked(account, org, row),
            "org_id": org,
            "wg_id": wg,
            "state": row.get("state"),
            "title": named.titles.get(str(row.get("task_id"))),
            "model_id": model_of(row.get("model_id")),
            **shown.of(row),
            **agent_fields(named.agents, row),
            **keys.of(org, row),
            **tickets.row_fields(row, topic_names),
            "created_at": row.get("created_at"),
            "last_activity_at": row.get("last_activity_at"),
            **({stalled.STALLED: found} if only and (found := checker.of(org, wg, row)) is not None else {}),
        }
        for row in rows
        if isinstance(row, dict)
    ]
    # "not unique" answers how far it could check (`RowFilter.checked`), never a failure
    checked = custom.checked() if custom is not None and wanted.not_unique else {}
    return tasks, truncated, checked


def task_list(account: Account, wg: str, query: ListQuery | None = None) -> dict[str, Any]:
    """The tasks of a workgroup with their verified titles, their main agents (`<name> #<number>`, ADR-095) and their
    ticket fields (ADR-107), filtered by the query (status, urgency, person and topic at the hub, GitHub organisation,
    repository and the title search here on the opened events), in its order; with "not unique" also `complete` and
    `unchecked` (`tickets.RowFilter`); with `--overview stalled` only the idle tasks whose agent announced further work
    of its own, each with `stalled`, and the answer counts them (`agent_platform.stalled`)."""
    wanted = (query or ListQuery()).checked()
    org = find_org(account, _id(wg))
    checker = stalled.Checker(account)
    tasks, truncated, checked = _listed(account, org, wg, wanted, checker)
    only = wanted.filters is not None and wanted.filters.overview == tickets.STALLED
    counted = checker.counts() if only else {}
    return {"org_id": org, "wg_id": wg, "tasks": tasks, "truncated": truncated, **checked, **counted}


def task_follow(account: Account, task: str, after: int, wait: int) -> dict[str, Any]:
    """The task's chat events after the scope position `after`, waiting up to `wait` seconds for the first one.

    The tool prints one JSON object per command, so following is a loop of calls: each returns the new events (opened
    and verified like `task show`) and `next_after`, the position to pass to the next call, and the task's state.
    While the hub has `auto_fix_conflicts` on, the chat includes the hand-overs of an auto-fix order
    (`pr.fix_instruction`, ADR-1088 section 10), each with its one `line` (`autofix.chat_line`, null for a body of
    another form). The placeholders of the events the hub's cleanup removed (`agent_platform.removed`) after `after`
    stand where their events stood, and `next_after` passes them too.
    """
    if after < 0 or not 0 <= wait <= FOLLOW_WAIT_MAX_S:
        raise PlatformError("invalid_argument")
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    deadline = time.monotonic() + wait
    # the hand-over of an auto-fix order (ADR-1088 section 10) is a kind of the hub only while its feature is on
    kinds = (*CHAT_KINDS, autofix.CHAT_KIND) if autofix.enabled(account) else CHAT_KINDS
    query = {"kinds": ",".join(kinds), "task": task}
    while True:
        items = scope_events(account, wg, query, after)
        if items or time.monotonic() >= deadline:
            break
        time.sleep(FOLLOW_POLL_S)
    events: list[dict[str, Any]] = []
    skipped = 0
    last = after
    ring = account.keys(org)
    for item in items:
        seq = item.get("scope_seq") if isinstance(item, dict) else None
        last = max(last, seq) if isinstance(seq, int) else last
        opened = _open(account, org, wg, item, ring)
        if opened is None or opened["task"] != task:
            skipped += 1
            continue
        if opened["kind"] == autofix.CHAT_KIND and "body" in opened:
            opened["line"] = autofix.chat_line(opened["body"])
        events.append(opened)
    answer = task_answer(account, task)
    now = answer["task"]
    gaps = removed.placeholders(account, wg, task, after)
    last = max([last, *(gap["seq"] for gap in gaps)])
    chat = removed.merged(annotate(account, (org, wg, task), events, None), gaps)
    return {
        "task_id": task,
        "url": task_url(account, org, task),
        "state": now.get("state"),
        "next": task_next(now, _main_row(answer), chosen_access(account, now)),
        "events": chat,
        "next_after": last,
        "unverified": skipped,
    }


def _strings(value: object) -> list[str]:
    """Every text inside an event body (nested objects and lists included)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def task_outputs(account: Account, place: tuple[str, str, str], session: str | None = None) -> Iterator[dict[str, Any]]:
    """The opened and verified `session.output` events of the task `place` = (org, wg, task) - of its session
    `session` alone when given (the hub filters by it) -, newest first, read from the end of the chat `OUTPUT_PAGE` at
    a time (HOT-29: the newest answer of a long task costs one request)."""
    org, wg, task = place
    ring = account.keys(org)
    query = {"kinds": "session.output", "task": task}
    if session is not None:
        query["session"] = session
    before: int | None = None
    while True:
        tail = newest_events(account, wg, query, OUTPUT_PAGE, before)
        yield from reversed(_opened(account, place, tail.items, ring)[0])
        if tail.next_before is None:
            return
        before = tail.next_before


def _pulls(account: Account, place: tuple[str, str, str], ring: KeyRing, items: list[Any], found: list[str]) -> int:
    """Adds the pull request addresses of the opened events among `items` to `found` (prompts do not count); the
    largest scope position among `items` (0 without one)."""
    events, _skipped = _opened(account, place, items, ring)
    for event in events:
        body = event.get("body")
        if event["kind"] != "prompt" and isinstance(body, dict):
            for text in _strings(body):
                found += [url for url in PULL_URL.findall(text) if url not in found]
    return max((scope_seq(item) for item in items), default=0)


def turn_ended(account: Account, place: tuple[str, str, str], answer: dict[str, Any]) -> bool:
    """Whether the final message of the last turn of the task's main session (`_main_item` of `answer`, the task's
    `GET /v1/tasks/{task}`) has reached the hub: an output with text whose `stop_reason` does not hand the turn on
    (`TURN_GOES_ON`), stored after the session's newest accepted prompt.

    The turn's start is an order, not a time: the guest journals the hook `UserPromptSubmit` `allow` of every accepted
    prompt in the same transaction as its `prompt_accepted` (`agent_guest.prompts`), and the runner passes the
    session's records on in journal order, so the session's events in the order the hub stored them say what came after
    it - no clock of the guest or of the device is compared. The main session's outputs and hooks are read together
    (the hub filters by the session), from the newest back to that hook: a poll usually costs one request, however many
    outputs subagents wrote. True as well when no final message can come any more (`NO_FINAL_STATES`), without a main
    session, and when no such hook is within `TURN_PAGES` pages (an agent program without the hook, or a turn longer
    than that): then the wait does not hold."""
    item = _main_item(answer)
    if item is None or item["session"].get("state") in NO_FINAL_STATES:
        return True
    org, wg, task = place
    ring = account.keys(org)
    query = {"kinds": "session.output,session.hook", "task": task, "session": str(item["session"]["session_id"])}
    before: int | None = None
    for _page in range(TURN_PAGES):
        tail = newest_events(account, wg, query, TURN_PAGE, before)
        for event in reversed(_opened(account, place, tail.items, ring)[0]):
            if event["kind"] == "session.hook":
                if _turn_start(event.get("body")):
                    return False
            elif _text(event) is not None and event["body"].get("stop_reason") not in TURN_GOES_ON:
                return True
        if tail.next_before is None:
            break
        before = tail.next_before
    return True


def _turn_start(body: object) -> bool:
    """Whether a `session.hook` body is the hook `UserPromptSubmit` `allow` of an accepted prompt (`turn_ended`)."""
    return isinstance(body, dict) and bool(body.get("event") == "UserPromptSubmit" and body.get("decision") == "allow")


def main_answer(account: Account, place: tuple[str, str, str], answer: dict[str, Any]) -> str | None:
    """The text of the newest output with text of a main session (`depth` 0 among the sessions of `answer`, the task's
    `GET /v1/tasks/{task}`) - never a subagent's: of the current main session (`main_session_id`), else of the main
    sessions before it, the newest first; each read from the end of its own outputs."""
    current = answer["task"].get("main_session_id")
    mains: list[str] = []
    for item in reversed(_objects(answer.get("sessions"))):
        session = item.get("session")
        found = session.get("session_id") if isinstance(session, dict) and session.get("depth") == 0 else None
        if isinstance(found, str):
            mains.insert(0 if found == current else len(mains), found)
    for session_id in mains:
        texts = (value for event in task_outputs(account, place, session_id) if (value := _text(event)) is not None)
        text = next(texts, None)
        if text is not None:
            return text
    return None


def asks_person(answer: dict[str, Any]) -> bool:
    """Whether the task of `answer` (its `GET /v1/tasks/{task}`) waits for a person's answer now: it no longer works
    (`SETTLED`) and its attention record's next step is an answer or an approval (`ASKED_ACTIONS`). The hub keeps the
    question open until a person answers, also while the session works on in a turn the platform started (ADR-076
    addendum 2026-12-14); such a task still works, so a wait for it goes on (a caller's loop never spins on it)."""
    row = answer["task"]
    return row.get("state") in SETTLED and record_field(row, answer.get("attention"), "next_action") in ASKED_ACTIONS


WAKES = frozenset({"wake_pending", "wake_unknown", "repair_place"})
"""The reasons of the hub's attention record while it wakes the task's agent for the end of a step (ADR-4685), and while
the task waits for a free place to be started for the repair of an ignored row (ADR-5456)."""


def being_woken(answer: dict[str, Any]) -> bool:
    """Whether the hub is waking the agent of the task of `answer` (its `GET /v1/tasks/{task}`) for the end of a step it
    waited for, or is to start its first one (`WAKES`)."""
    return record_field(answer["task"], answer.get("attention"), "reason") in WAKES


def task_wait(account: Account, task: str, timeout: int) -> dict[str, Any]:
    """Waits up to `timeout` seconds until the task no longer works (`SETTLED`) and answers once.

    The chat is read page by page, from the start and then after the last position (one page held at a time, so the
    length of a task does not matter, HOT-29): `pull_requests` are the GitHub pull request addresses the task's
    sessions and operations created or mentioned (in order, each once; the prompts do not count), `next_after` the
    position for a later `task follow`. The answer is the text of the newest `session.output` of a main session (at
    most `ANSWER_MAX` characters), read from the end of the main sessions' own outputs (`main_answer`) with the task
    row the wait read last: a subagent's output is never the answer. `timed_out` is true when the time ran out while
    the task still worked.

    A task that waits after a turn (`idle`, `waiting`) whose main session's final message of that turn has not reached
    the hub has not settled either (`turn_ended`): the guest writes one output per assistant message, the last one
    last, and it can reach the hub after the session's state (2026-12-14: 2 minutes 37 seconds); an earlier text of the
    same turn, which hands the turn on to a tool, does not end the wait. The turn's start is taken from the order of
    the main session's events, never from a clock, and a main session that stopped, was suspended or failed does not
    hold the wait (`NO_FINAL_STATES`). The wait goes on for it at most
    `ANSWER_GRACE_S` seconds (and never past `timeout`); when that time runs out first, `timed_out` is true, so the
    caller never takes an earlier text for the last one. A poll costs about two requests while the task works and
    about five while it is held (the chat after its position, the task row, the queue, the row again and the main
    session's newest outputs).

    A task that waits (`idle`, `waiting`) while a prompt is still in its queue (`task_queue`: routed to a live main
    session and not delivered yet, also one whose withdrawal may still end too late) has not settled: its newest answer
    belongs to an earlier prompt. The wait goes on; when the time runs out first, `prompt_pending` is true, so the
    caller never takes the earlier answer for the answer to its prompt. A failed task keeps its undelivered prompts for
    "Retry" (not in the queue): its state says so.

    A task that no longer works and waits for a person's answer (`asks_person`) has settled at once and is never held
    for the output of its turn: `agent_state` and `next_action` (as `task show` names them) tell the caller that it
    waits for a person (2026-12-14, task 01a27503). Its queue is read like every waiting task's: a prompt still in it
    (sent while the session worked, in the turn that asked) holds the wait and sets `prompt_pending`, question or not.
    While its session works on in a turn the platform started, the question stays open but the task works: the wait
    goes on as for every task and names the two fields when it ends.

    The task's state is the hub's one derivation (ADR-4759): a task whose main session ended its turn still works while
    a subagent works or a machine is busy with an operation of it, and it is `pending` or `unknown` while something of
    it waits or its device is silent. None of these is settled, so the wait goes on; `waits` names what the task waits
    for, each with its beginning, also when the time ran out. `stop` names a turn the model
    provider refused (`provider_stop`): while the platform continues it by itself (`continues`) the task has not
    settled and the wait goes on, `timed_out` true when the time runs out first, and so it does while nobody knows
    whether the turn goes on (`continues` null); a stop nothing continues settles the
    wait at once when the main session's own turn was refused, without waiting for a final message that never comes;
    after a stop of a subagent the final message of the main turn is waited for as for every turn.

    A task whose agent the hub is waking for the end of a step (`being_woken`, ADR-4685) has not settled either: its
    session rests, but its next turn follows by itself. The wait goes on until that turn ended or the hub gave the wake
    up (`agent_reason` `wake_undelivered`); when the time runs out first, `timed_out` is true and `agent_reason` names
    the wait. So does one that waits for a free place to be started (`agent_reason` `repair_place`, ADR-5456).
    """
    if not 0 <= timeout <= WAIT_MAX_S:
        raise PlatformError("invalid_argument")
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    place = (org, wg, task)
    ring = account.keys(org)
    deadline = time.monotonic() + timeout
    query = {"kinds": ",".join(CHAT_KINDS), "task": task}
    after = 0
    pulls: list[str] = []
    grace: float | None = None
    while True:
        for items in scope_pages(account, wg, query, after):
            after = max(after, _pulls(account, place, ring, items, pulls))
        found = task_answer(account, task)
        pending = False
        if found["task"].get("state") in WAITING_FOR_ANSWER:
            waiting = bool(queued(account, task)["prompts"])
            # the row again after the queue: a prompt delivered between the two reads has left the queue and made the
            # task `working` in the same hub transaction, so an empty queue and a waiting row mean the turn has ended
            found = task_answer(account, task)
            pending = waiting and found["task"].get("state") in WAITING_FOR_ANSWER
        row = found["task"]
        asks = asks_person(found)
        # a prompt still in the queue holds the wait also for a task that asks a person: its answer is yet to come
        stop = provider_stop(found)
        # a turn the model provider refused that the platform continues by itself has not settled (ADR-4581), nor has a
        # task whose agent is being woken for the end of a step (ADR-4685): the next turn follows by itself; nor has one
        # of which nobody knows whether it goes on (`continues` None)
        goes_on = (stop is not None and stop["continues"] is not False) or being_woken(found)
        settled = row.get("state") in SETTLED and not pending and not goes_on
        # the turn has ended, but its final message of the main session has not reached the hub yet; each new hold
        # starts the grace anew - never for a task that waits for a person's answer, and never for a turn of the main
        # session the provider refused, which has no final message; a subagent's stop leaves the main turn's message due
        refused = stop is not None and main_refused(found)
        waits = row.get("state") in WAITING_FOR_ANSWER and not refused
        held = settled and not asks and waits and not turn_ended(account, place, found)
        grace = (time.monotonic() + ANSWER_GRACE_S if grace is None else grace) if held else None
        settled = settled and not held
        remaining = (deadline if grace is None else min(deadline, grace)) - time.monotonic()
        if settled or remaining <= 0:
            break
        time.sleep(min(FOLLOW_POLL_S, remaining))
    answer = main_answer(account, place, found)
    result: dict[str, Any] = {"task_id": task, "url": task_url(account, org, task), "state": row.get("state")}
    reason = row.get("state_reason")
    if isinstance(reason, str) and reason:
        result["reason"] = reason
    return {
        **result,
        "answer": None if answer is None else answer[:ANSWER_MAX],
        "pull_requests": pulls,
        "timed_out": not settled,
        "prompt_pending": pending,
        "next_after": after,
        "agent_state": record_field(row, found.get("attention"), "agent_state"),
        "agent_reason": record_field(row, found.get("attention"), "reason"),
        **({"pulls_unfinished": True} if unfinished_beside(found) else {}),
        "next_action": record_field(row, found.get("attention"), "next_action"),
        **standstill(row, found.get("attention")),
        "waits": waits_of(row),
        "stop": stop,
    }


def _text(event: dict[str, Any]) -> str | None:
    """The text of an opened `session.output` (None for a locked one or one without text)."""
    body = event.get("body")
    text = body.get("text") if isinstance(body, dict) else None
    return text if isinstance(text, str) else None
