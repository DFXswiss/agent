"""`diagnose [--task <id>]` (11-agent-access.md section 8.4): why a task does not start.

Checks organizations, model access and the credentials it needs (incl. the expiry of a login token), the devices the
user's requests can reach and, with `--task`, the task's state, its waiting reason (ADR-075 section 7: a task is
always created and waits `scheduling` with a reason of `WAITING`) and its last transition. Every finding is a `reason`
of `REASONS` with its fixed `next` step; nothing the hub sends is printed as text (unknown hub reasons become
`task_waiting`).

A task without a named program runs on a subscription of any registered provider, so the check reads every own record of
every one (`subscriptions.own_records`) and has a finding only while none of them can be used: a record can that serves
a session, by its use or as the one of the own sessions, with a login that has not expired. Otherwise each provider with
a stored record is named with the state closest to that (`STATES`), and every provider while the user stored none;
`unused` is a login whose record is only measured, and its finding names those records (`subscription_ids`). That is no
check of one organization: a record may serve another one than the task's. A missing, expired, unreadable or unused
login (`LOGIN_REASONS`) is no finding while the user's setting `fallback.own_to_dfx` is on (ADR-081 section 1: a task
of the preference `auto` or `subscription` then uses DFX access when the own access cannot be used; read with
`agent_platform.modelaccess.fallback_body`, defaults when the hub sends none). A missing API key stays one: an explicit
`api_key` preference has no fallback (ADR-081 section 1).

A task is `task_running` only while it works (KONZEPT E-106, ADR-4759). One that only waits is `task_pending`
(`task_starting` while its main session starts) with the causes and beginnings the hub names (`waits`), one whose device
is silent is `device_silent`, one with a test whose runner does not report whether it runs is `test_unreported`, and one
whose agent ended its turn is `task_idle` where the hub does nothing more with it (below). Only `task_running`,
`task_idle` and `task_waking` (below) are healthy (`HEALTHY`): in every other case the caller learns what the task
waits for.

A session of an open task, the main one or a subagent, that is still on its way to its first turn longer than the limit
of its state (`START_LIMITS`; since its newest transition into the state, else its creation) is a finding instead of
those words, the one that waits longest: `session_queued` while no device took it, else `session_start_stuck` - its
device has not handed the prompt to the agent yet, for example while it still catches up on the workgroup's events
(05-runner.md section 2.3). The finding names the session, its place below the main agent, its state, since when and its
age. A `scheduling` task keeps the finding of its reason, and gets this one beside it.

A running task whose queue (`GET /v1/tasks/{task}/queue`) holds a prompt for a session that could take it now
(`TAKING`: `idle`, `suspended` or `resuming`, read from the task's `sessions` by the row's `session_id`) and that has
waited more than `PROMPT_WAIT_SECONDS` while its device is online (`waiting`) and the session does not hold its
prompts on purpose (its `state_reason` is not one of `HOLDING_REASONS`, the task's attention record names no wait or
hold of it - `HOLDING_RECORDS` with the session as `ref_id` -, and the task's `urgency_hold` names another session or
none), or one the hub marks `undelivered` for the reason `not_taken` or `session_paused` (`STUCK_REASONS`), is
`prompt_undelivered` instead of `task_running`: the prompt was recorded but has not reached the agent (2026-12-15: two
prompts to idle sessions waited almost five minutes on a device whose delivery was held up, and diagnose said
`task_running`). A follow-up that waits behind a running turn (`session_working`), a device that is offline
(`device_offline`, the devices check names it), a session that holds its prompts on purpose (a model-quota wait or an
urgency hold, a credit or budget stop: before five minutes by its `state_reason`, the attention record or the task's
`urgency_hold`, after them by the hub's mark `session_held`) or still starts or ends is ordinary and no finding.

The reason `model_quota_exhausted` alone holds nothing: it stays on a `suspended` session after the hub lifted the wait
(an urgency hold released, quota back), and the session is then resumed by its next prompt. Taken as a hold, it made
diagnose answer `task_running` for prompts that waited for minutes (2026-12-19, tasks #1718 and #2216). While the wait
holds, the hub's attention record names it (`quota_wait`, `quota_choice`, `urgency_hold`, `credit_empty`).

A running task with a session, the main one or a subagent, that is `resuming` since more than `STUCK_SECONDS` (its
newest transition into it) is `session_resume_stuck` instead of `task_running`, also when no prompt waits: a session its
device resumes for a notice of the platform has no prompt in the queue, so `prompt_undelivered` never names it
(2026-12-26: three such sessions, and diagnose said `task_running`).

A start is decided within seconds. A session of the task, the main one or a subagent, that is still `requested` more
than `UNDECIDED_SECONDS` after its creation although it has a device that is online, or without a device while the task
names no reason, is `session_start_undecided`, whatever state the task has (`start_undecided`): the platform owes it the
decision, or its device has not taken the start. A session without a device that names its reason waits for it and is
none, and so is every session of a task that failed, is closed or names the reason it waits for. An automatic attempt
waits for its time first (`recovery_not_before`, the task's reason `ATTEMPT`) and counts from then on.

The hub raises an alarm of its own on such a start. For a platform admin, `starts_unmeasured` names a hub that no longer
looks for them (the rule `agent-hub-start-unmeasured`, `starts_unmeasured`): that alarm is silent then and proves
nothing.

`access_decisions_late` names the platform's side of it: decisions which subscription a session of the user may use
have been open for more than `DECISIONS_SECONDS` (`access_decisions` of `GET /v1/me`) without having failed
(`decisions_late`).

A task whose turn the model provider refused stands still and is no `task_running` either (KONZEPT E-106, ADR-4686):
`task_continues` while the platform continues it, else `task_needs_person`, each with the `cause`. Both follow the
hub's attention record and the task's stop (`agent_platform.tasks.provider_stop`); the findings above come first. A stop
behind which the session waits for quota (`quota_wait` with its `wait_until`) is continued at that time.

A resting task with an open pull request that nobody moves on is not healthy either (ADR-1517 section 10): the hub's
attention record names it, and its reason is the finding instead of `task_running` (`STANDING`) - `pulls_unheard` while
the computer of its agent takes no notice of the hub, so nobody knows whether the agent still works, and
`pulls_unfinished` once the platform's wakes changed nothing. A failed task whose wakes are used up has both findings,
`task_failed` and after it `pulls_unfinished` (`unfinished_beside`).

A task whose agent the hub is waking for the end of a step, or could not wake for it, is no `task_running` either: its
attention record names that (`WAKE_RECORDS`, ADR-4685). A finding of this and the paragraph above carries the record's
beginning as `since`.

Nor is a resting task whose end the hub cannot prove (ADR-4681 section 9): a turn of it stopped early and nothing
settled that since (`ended_early`), nobody checked the end of its last turn (`end_unchecked`), or closing the task may
lose something (`result_unread`, `pull_missing`, `terminal_open`, `files_unsaved`, `files_unknown`). Each is the finding
of its own name (`STANDING`), so diagnose and the page name the same cause.

A resting task none of this is found of is named by what the hub does next with it (`hub_next` of its attention record,
`STANDS`, ADR-4783), as the task page and `task show` say it: `task_idle` where nothing is left to do, else one that is
not healthy, `task_continues`, `task_needs_person`, `task_merges`, `task_watches_pull` or `task_unknown`. A task that
works or waits is `task_needs_person` as well while its record asks a person, and one that waits `task_unknown` while
the device its wait depends on is silent.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from agent_platform.account import Account
from agent_platform.claude import LOGIN_TOKEN
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.modelaccess import FALLBACK_DEFAULTS, fallback_body
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.subscription_kinds import API_KEY_KINDS, BY_KIND, SUBSCRIPTIONS

REASONS: dict[str, str] = {
    "no_org": "Create an organization or join one (`agent-platform org create` / `org join`).",
    "claude_missing": "Run `agent-platform claude connect` or `agent-platform claude setup-token --email <address>`.",
    "claude_expired": (
        "Run `agent-platform claude sync` after using Claude Code once, or `agent-platform claude setup-token --email "
        "<address>`."
    ),
    "claude_unreadable": (
        "Store the Claude login again (`agent-platform claude connect` or `agent-platform claude setup-token --email "
        "<address>`)."
    ),
    "claude_unused": (
        "The Claude login is stored in a subscription that is only measured, so no session uses it. `subscription_ids`"
        " names it; `agent-platform subscriptions use --id <id> --org <org_id>` releases it to an organization."
    ),
    "openai_missing": (
        "Run `agent-platform program login`, or store the token of your ChatGPT login (`agent-platform credentials"
        " set-subscription --family openai`)."
    ),
    "openai_expired": (
        "Run `agent-platform program login` again, or store a new token of your ChatGPT login (`agent-platform"
        " credentials set-subscription --family openai`)."
    ),
    "openai_unreadable": "Store the ChatGPT login again (`agent-platform program login`).",
    "openai_unused": (
        "The ChatGPT login is stored in a subscription that is only measured, so no session uses it. `subscription_ids`"
        " names it; `agent-platform subscriptions use --id <id> --org <org_id>` releases it to an organization."
    ),
    "api_key_missing": "Store an API key (`agent-platform credentials set-api-key`) or change the model access.",
}
# Waiting reasons of a `scheduling` task (ADR-075 section 7, `contracts/enums/task-states.json`).
WAITING: dict[str, str] = {
    "no_device": (
        "Assign a device to the workgroup (`agent-platform device assign --wg <wg_id>`) or to the whole organization"
        " (`agent-platform device assign --org <org_id>`, admins), or make this computer one (`agent-platform device"
        " add --this-computer --wg <wg_id>`); the task starts by itself."
    ),
    "device_offline": "The device is offline; wait a few minutes or assign another device.",
    "capacity_exhausted": (
        "All devices are busy, or a device just added still builds its image (a few minutes); the task starts by"
        " itself when one is ready."
    ),
    "platform_access_required": (
        "The organization has no device of its own and no access to the devices of DFX; assign an own device or ask"
        " DFX for access. The task starts by itself then."
    ),
    "wg_vm_limit": (
        "The workgroup uses as many VMs as allowed; the task starts when one of its VMs has room, or when DFX raises"
        " the limit."
    ),
    "placement_full": (
        "The chosen device or VM is full; wait, or let the platform choose (`agent-platform api PUT"
        ' /v1/tasks/<task_id>/placement --body \'{"device_id":null,"vm_id":null}\'`).'
    ),
    "placement_offline": (
        "The chosen device is offline; wait for it, or let the platform choose (`agent-platform api PUT"
        ' /v1/tasks/<task_id>/placement --body \'{"device_id":null,"vm_id":null}\'`).'
    ),
    "keys_pending": (
        "The device given to the organization still lacks this workgroup's key; it gets it as soon as a member's"
        " client or a device that holds the key is online. The task starts by itself."
    ),
    "load_unknown": (
        "No device reports its load: the devices are online, but none sent a current load measurement, so the"
        " platform places no session there. The task starts by itself with the next measurement; a device that never"
        " reports one runs an older runner and must be updated (`agent-platform device list` shows the load)."
    ),
    "device_outdated": (
        "The task's model is chosen and no device of the workgroup runs a runner that knows chosen models yet. Update"
        " such a device or clear the model (`agent-platform task model --task <task_id> --model default`); the task"
        " starts by itself then."
    ),
    "device_failed": (
        "Interrupted: the device the task ran on failed. It continues by itself on another device as soon as one is"
        " free, or there once the device is back. A task a platform operator placed on that device moves as well;"
        " nothing to do."
    ),
}
REASONS |= WAITING
# The next step of a task whose newest session failed for a reason that a command fixes
# (`contracts/enums/session-failure-reasons.json`); any other reason is `task_failed`. The one of a task without a pin
# holds for the owner's model access `auto`, which takes either; `ACCESS` holds the others.
FAILED: dict[str, str] = {
    "model_access_unavailable": (
        "Connect the model access: `agent-platform claude connect` (the Claude Code login of this computer), or an"
        " API key (`agent-platform credentials set-api-key`). The task then continues by itself."
    ),
}
REASONS |= FAILED
# The same step by the model access the task's owner chose (`agent_hub.sessions.model_kinds`: a task without a pin goes
# on only with an access that choice takes), as the card of the web app says it (`askedAccess`): no login of another
# kind continues the task, and none does while only DFX access is allowed. `OTHERS`: the hub tells nobody else the
# owner's choice. `chosen_access` names it `FOREIGN`.
FOREIGN = "others"
OTHERS = "This task waits until its owner connects the model access it uses."
ACCESS: dict[str, str] = {
    "auto": FAILED["model_access_unavailable"],
    "subscription": (
        "Connect the model access your settings choose: `agent-platform claude connect` (the Claude Code login of this"
        " computer). The task then continues by itself."
    ),
    "api_key": (
        "Connect the model access your settings choose: an API key (`agent-platform credentials set-api-key`). The task"
        " then continues by itself."
    ),
    "platform": (
        "Your settings allow only the DFX platform, which is not available for this task. Choose another access"
        " (`agent-platform settings set --model-access auto`), then write to the task to continue it."
    ),
}
# The same step for a hosted orchestrator that an organization serves (`serving_org_id` of the task row), of either
# agent program: only a subscription of that organization continues it, whatever the task is pinned to and its owner
# chose.
SERVED = (
    "This task runs on the subscriptions of an organization of its owner, and none of them gives it access now. An"
    " admin of that organization signs in to one of them again or connects another one; the task then continues by"
    " itself. `agent-platform subscriptions list` shows them to its members. A login of your own does not continue it."
)
# The same step for a task pinned to a combination (ADR-1027) whose session found no access of the pinned kind
# (`combination_unavailable` with the detail `credential`, or `model_access_unavailable`), by provider family and access
# kind.
CONNECT: dict[tuple[str, str], str] = {
    ("claude", "subscription"): (
        "Connect the pinned model access: `agent-platform claude connect` (the Claude Code login of this computer)."
        " The task then continues by itself."
    ),
    ("claude", "api_key"): (
        "Connect the pinned model access: an API key (`agent-platform credentials set-api-key`). The task then"
        " continues by itself."
    ),
    ("openai", "subscription"): (
        "Connect the pinned model access: `agent-platform program login` (the login of a ChatGPT subscription)."
        " The task then continues by itself."
    ),
    ("openai", "api_key"): (
        "Connect the pinned model access: an API key (`agent-platform credentials set-api-key --family openai`). The"
        " task then continues by itself."
    ),
}
REASONS |= {
    "task_failed": "Send the prompt again or start a new task.",
    "task_closed": "The task is closed; start a new task.",
    "task_waiting": "The task waits for the hub to schedule it; check again in a minute.",
    "task_running": "The task runs; nothing to do.",
    "task_idle": (
        "The agent ended its turn, and nothing of the task runs or waits. Read its answer (`agent-platform task show"
        " --task <task_id>`); a new prompt continues the task."
    ),
    "task_pending": (
        "Nothing of the task runs now: it waits and goes on by itself. `waits` names each cause and since when. Check"
        " again later; a wait that grows for hours is worth a look at what it waits for."
    ),
    "task_starting": "The task's agent is starting and does not run yet; check again in a minute.",
    "device_silent": (
        "The device the task was running on does not answer, so nobody can say whether the task still runs. If the"
        " device stays away, the platform continues the task on another one by itself."
    ),
    "test_unreported": (
        "A test of the task was handed to a device whose runner does not report whether it runs or still waits for its"
        " machine. The task goes on by itself with the result; an update of the runner on that device makes it say so."
    ),
    "model_refused": (
        "The model provider refused the agent's last request, and nothing continues it by itself. Send a prompt to"
        " continue the task (`agent-platform task prompt`); if the reason of the stop is a login or a bill, fix that"
        " first."
    ),
    "task_confirmation": (
        "A mail or a Telegram message of the task waits until the person whose account sends it confirms it. That"
        " person sees it with `agent-platform vault held` and decides with `agent-platform vault decide`. Without a"
        " decision within 15 minutes it is not sent, and the task goes on by itself."
    ),
    "session_queued": (
        "A session of the task has waited for more than five minutes for a place on a device. It starts by itself as"
        " soon as a device has room; `agent-platform device list` shows the devices and their load."
    ),
    "task_waking": (
        "A step the task waited for has ended, and the platform is waking its agent, which goes on by itself; nothing"
        " to do."
    ),
    "task_wake_unknown": (
        "A step the task waited for has ended, but the device of its agent is not reachable: whether the agent works is"
        " unknown. The platform wakes it when the device is back. After an hour without the device the task counts as"
        " stuck; a prompt then continues it."
    ),
    "task_wake_undelivered": (
        "The task is stuck: a step it waited for has ended, but the platform could not wake its agent for it and has"
        " given up. Write to the task: a prompt continues it."
    ),
    "session_start_stuck": (
        "A session of the task has been starting on its device for unusually long without its prompt reaching the"
        " agent (the device may still be catching up on the workgroup's events). The hub ends a start that does not"
        " finish and starts it again by itself; not to wait for that, end the session (`agent-platform session stop"
        " --session <session_id>`) and send the prompt again."
    ),
    "session_start_undecided": (
        "A session of the task was asked for and its start has not been decided or taken by its device yet, which takes"
        " seconds as a rule. The platform repeats a start that got lost by itself; check again in a minute. A session"
        " that stays so is a defect of the platform: report it with the task's ID."
    ),
    "starts_unmeasured": (
        "The hub has not looked for starts without a decision for more than two minutes, so a start that got lost is"
        " neither repeated nor counted. Read the hub's log for its job `sessions.first_start`; when it says nothing,"
        " the jobs of the hub stand still and the hub needs a restart."
    ),
    "access_decisions_late": (
        "The platform has not decided yet what a change of your subscriptions means for your live sessions, which takes"
        " seconds as a rule. Starts do not wait for it and running sessions go on; a session that waits for a"
        " subscription may resume late. Check again in a minute."
    ),
    "prompt_undelivered": (
        "A prompt of the task was recorded but has not reached its session although the session runs no turn (it is"
        " idle or paused) and its device is online: `agent-platform task queue --task <task_id>` shows it and, after"
        " five minutes, why (`not_taken`: the idle session did not take it; `session_paused`: the session is paused or"
        " resuming). The platform hands it to a next attempt by itself, after five minutes at the earliest and later"
        " while the reports of the session's device are late; check again then. Do not send it again: it would run"
        " twice."
    ),
    "session_resume_stuck": (
        "A paused session of the task has been resuming for more than ten minutes and has not come back. The hub ends"
        " a main session after about twenty minutes while its device is online (a monitor's after an hour at most): a"
        " new session then takes a prompt or an instruction that is still open, and without one the task rests until"
        " its next prompt. A subagent is ended as well, but not always started again. Not to wait for that, end the"
        " session (`agent-platform session stop --session <session_id>`). Before you write to the task again, look at"
        " `agent-platform task queue --task <task_id>`: a prompt listed there still waits; sent again, it would run"
        " twice."
    ),
    "task_continues": (
        "The task waits and does not work now: the platform continues it by itself, at `retry_at` where that is known."
        " `agent-platform task show --task <task_id>` names what it waits for. Nothing to do."
    ),
    "task_needs_person": (
        "The task stands still and the platform does not know that it goes on by itself: a person has the next step."
        " `agent-platform task show --task <task_id>` names the reason; write to the task to continue it. While its"
        " device is offline (`agent-platform device list`) it is unknown whether it still goes on there."
    ),
    "pulls_unheard": (
        "Unknown whether the task's agent still works: its computer has not taken the platform's reminder about an open"
        " pull request. Check that the computer is on and online (`agent-platform device list`); it gets the reminder"
        " by itself once it answers again."
    ),
    "pulls_unfinished": (
        "The task rests with an open pull request, and the platform's wakes did not move it on; it sends no further one"
        " for this state. `agent-platform task show --task <task_id>` shows the pull request and what it lacks; write"
        ' to the task what to do next (`agent-platform task prompt --task <task_id> --text "…"`).'
    ),
    "ended_early": (
        "The task's agent stopped before its work was finished, and no later turn finished it, so the platform does not"
        " close the task. Write to the task: a prompt continues the work. If nothing is left to do, close the task."
    ),
    "end_unchecked": (
        "Unknown whether the work is finished: nobody checked whether the last turn stopped early, so the platform does"
        " not close the task by itself as delivered. Once its pull requests are merged or closed it still does, unless"
        " an earlier turn stopped early and nothing settled that. Read the last answer; write to the task if work is"
        " left, or close the task."
    ),
    "result_unread": (
        "Unknown whether the work is finished: the last turn left an operation or a subagent at work, and its agent has"
        " not read that result yet. The platform may still wake the agent for it, at the latest 75 minutes after that"
        " end; a prompt continues the task at once."
    ),
    "pull_missing": (
        "Unknown whether the work is finished: the task changed a repository, and no pull request holds the changes."
        " Closing the task would lose them. Write to the task to open a pull request, or close the task if the changes"
        " are not needed."
    ),
    "terminal_open": (
        "The platform does not close the task, because a terminal is attached to its session. Detach the terminal when"
        " you no longer need it."
    ),
    "files_unsaved": (
        "Unknown whether the work is finished: the task's session holds files git does not, and closing the task would"
        " lose them. Write to the task to commit and push them, or close the task if they are not needed."
    ),
    "files_unknown": (
        "Unknown whether git holds every file of the task's session: its computer has not said so, or a subagent is"
        " still open. Check that the computer is on and online (`agent-platform device list`); a prompt starts the next"
        " turn, after which it reports again."
    ),
}
UNPROVEN = frozenset(
    {
        "ended_early",
        "end_unchecked",
        "result_unread",
        "pull_missing",
        "terminal_open",
        "files_unsaved",
        "files_unknown",
    }
)
"""The reasons for which the hub does not close a resting task, because it cannot prove its end (ADR-4681 section 9)."""
# The next step of a `task_needs_person` whose turn the model provider refused, by the reason of the stop; any other
# reason gets the step of `REASONS`.
REFUSED: dict[str, str] = {
    "model_authentication_failed": (
        "The model provider refused the login. Whoever owns the subscription signs in to it again (`agent-platform"
        " claude connect` or `agent-platform program login`); the task then continues by itself."
    ),
    "model_billing_error": (
        "The model provider refused the request for want of credit. Add credit at the provider or connect another model"
        " access, then write to the task to continue it."
    ),
    "model_access_unavailable": (
        "No model access serves a subagent of the task. Whoever owns the task signs in to a subscription or stores a"
        " key (`agent-platform claude connect` or `agent-platform program login`); the subagent then continues by"
        " itself."
    ),
}
CREDIT_STOP = "model_billing_error"
"""The stop no wait for quota ends: a person adds credit."""
STANDING = frozenset({"pulls_unheard", "pulls_unfinished"}) | UNPROVEN
"""The reasons of the task's attention record that are a finding of the same name (module docstring)."""
REASONS |= {
    "task_merges": "The hub merges the pull request of the task by itself.",
    "task_watches_pull": (
        "No agent works on the task; the hub follows its open pull request. `task show` names what the pull request"
        " lacks. Write to the task to have an agent go on with it."
    ),
    "task_unknown": (
        "The hub does not know whether the task goes on: the computer it depends on does not answer, or the hub has not"
        " derived the next step yet. Check again in a minute."
    ),
}
STANDS: dict[str, str] = {
    "continues": "task_continues",
    "person": "task_needs_person",
    "merges": "task_merges",
    "watches_pull": "task_watches_pull",
    "nothing": "task_idle",
    "unknown": "task_unknown",
}
"""What the hub does next with a task that stands still (`hub_next` of its attention record, ADR-4783) as the reason of
the finding, where the state of the task does not say it (`_open`): the task page, `task show` and diagnose say the same
from that one record, and a finding says no more than the record proves (a task may ask a person while a subagent of it
works). Without a next step (an older hub) the state decides."""
TAKING = frozenset({"idle", "suspended", "resuming"})
"""The states of a session that runs no turn and could take a waiting prompt now
(`contracts/enums/session-states.json`): a prompt it holds is a finding; one held by a `working` session waits behind
the running turn on purpose."""
STUCK_REASONS = frozenset({"not_taken", "session_paused"})
"""The hub's reasons of an `undelivered` mark (`agent_hub.tasks.queue.REASON_OF_STATE`) that name a prompt an idle or
paused session did not take; `session_working`, `device_offline`, `session_held`, `session_starting` and
`session_ending` are ordinary waits."""
HOLDING_REASONS = frozenset({"credit_exhausted", "budget_exceeded"})
"""The `state_reason`s of a session that holds its prompts on purpose (a credit or budget stop:
`agent_hub.failover.watchdog.HOLDING_REASONS`, which this package may not import): its waiting prompt is no finding,
and the hub marks it `session_held` after five minutes instead of handing it to a next attempt. A model-quota wait is
read from the attention record (`HOLDING_RECORDS`), never from its reason (module docstring)."""
HOLDING_RECORDS = frozenset({"quota_wait", "quota_choice", "urgency_hold", "credit_empty"})
"""The reasons of the task's attention record (`agent_hub.attention.derive`, rules 2a and 6) that name a wait or hold
of the session in its `ref_id`: the hub's sign of a session that holds its prompts on purpose (its `wait_until`, which
the task's session rows do not carry, an open urgency hold, a used-up credit)."""
WAKE_RECORDS = {
    "wake_pending": "task_waking",
    "wake_unknown": "task_wake_unknown",
    "wake_undelivered": "task_wake_undelivered",
    "confirmation": "task_confirmation",
}
"""The finding of a task whose agent the hub is waking for the end of a step, or could not wake for it, by the reason of
its attention record (ADR-4685): such a task neither runs nor is it finished (KONZEPT E-106). `confirmation`: a send of
the task waits for a person (ADR-4759), also while another part of it works."""
GOES_ON = frozenset({"task_running", "task_waking"})
"""The findings of a task that works or whose agent goes on in a moment."""
PROMPT_WAIT_SECONDS = 120
"""How long a prompt may wait in the queue of a running task while its device is online before diagnose names it: a
delivery takes seconds (hint, pull, hand-over, typing), and the hub's watchdog acts after five minutes at the earliest
(`agent_hub.failover.watchdog.PROMPT_SECONDS`, which this package may not import; later while the reports of the
session's device are late, ADR-371)."""
_OF_STATE = {
    "working": "task_running",
    "running": "task_running",
    "pending": "task_pending",
    "unknown": "device_silent",
    "starting": "task_starting",
    "idle": "task_idle",
}
"""The finding of an open task that has a place, by its state (`contracts/enums/task-states.json`; `running` of a hub of
an older release)."""
UNREPORTED = "test_unreported"
"""The reason of an `unknown` task that is a finding of its own; every other one is `device_silent`."""
HEALTHY = GOES_ON | {"task_idle"}
"""The findings that need nobody."""
RESUMING = "resuming"
REQUESTED = "requested"
STUCK_SECONDS = 600
"""How long a session may stay in `agent_starting`, `prompt_delivering` or `resuming` before diagnose names it: above a
slow but working start (5 to 8 minutes for fourteen starts at once, the docstring of `agent_hub.failover.watchdog`) and
below the watchdog's `MAX_SECONDS` of these states (900 s, and 1200 s also for `resuming`), after which the hub ends the
session as `stalled` and starts it again (a resumed one only when a prompt or an instruction of it is open).
That window has another job - ending the session - and this package may not import the hub
(tests/platform/test_import_boundaries.py); diagnose tells the user in between, while the session may still go on."""
QUEUED_SECONDS = 300
"""The same for the steps before: a place, a VM and a sandbox take seconds, and the hub's watchdog ends a session that a
device took and that stays in one of them after 600 s; one no device took has no limit there, so it is only named here.
Half of that limit is above every ordinary step and still leaves time to act."""
START_LIMITS = {
    REQUESTED: QUEUED_SECONDS,
    "vm_assigning": QUEUED_SECONDS,
    "vm_ready": QUEUED_SECONDS,
    "sandbox_ready": QUEUED_SECONDS,
    "agent_starting": STUCK_SECONDS,
    "prompt_delivering": STUCK_SECONDS,
}
"""Seconds a session may stay in each state before the agent has its prompt (`contracts/enums/session-states.json`)."""
UNDECIDED_SECONDS = 30
"""How long a session may stay `requested` without a named reason before diagnose names it: the hub decides a start in
the request that asks for it or right after its answer, looks for one that got lost every few seconds, and an online
device takes it within seconds."""
ATTEMPT = "recovering"
"""The reason of a task whose automatic attempt waits for its time (`contracts/enums/task-states.json`)."""
UNMEASURED_RULE = "agent-hub-start-unmeasured"
"""The alert rule on a hub that no longer looks for starts without a decision (08-monitoring.md section 4)."""
ADMIN_ROLES = frozenset({"operator", "inviter"})
"""The platform roles that read the alert rules (`platform:admin`)."""
DECISIONS_SECONDS = 60
"""How long an access decision may be open before diagnose names it: a drain takes seconds, and the hub's job takes up a
decision whose signal was lost within 40 seconds."""
UNUSED, EXPIRED, UNREADABLE, MISSING = STATES = ("unused", "expired", "unreadable", "missing")
"""What keeps a provider's own logins from serving a session, the one closest to a usable login first (`_logins`)."""
LOGIN_REASONS = frozenset(f"{entry.family}_{state}" for entry in SUBSCRIPTIONS for state in STATES)
"""The findings of the own subscription logins, one of each state per registered provider, which `fallback.own_to_dfx`
covers (ADR-081 section 1)."""
RENEWED = "oauth_login"
"""The kind of a login a device renews before its token expires, while it holds its refresh token."""


def _without_access(row: dict[str, Any], session: dict[str, Any] | None = None) -> bool:
    """The task failed for want of a model access; `session`: its main session, which alone tells that of a pinned
    task whose reason names no more than its combination."""
    reason = row.get("state_reason")
    if row.get("state") != "failed":
        return False
    no_record = reason == "combination_unavailable" and (session or {}).get("combination_detail") == "credential"
    return no_record or reason == "model_access_unavailable"


def chosen_access(account: Account, row: dict[str, Any]) -> str | None:
    """Whose login the next step of a failed task names (`task_next`): `FOREIGN` for a task of somebody else, whose
    choice the hub does not tell, else the model access the owner chose (`GET /v1/me`) when the step depends on it - for
    a task without a pin that no organization serves; None for any other task."""
    if row.get("state") == "failed" and row.get("owner_id") != account.user_id:
        return FOREIGN
    decided = isinstance(row.get("combination"), dict) or row.get("serving_org_id") is not None
    if decided or not _without_access(row):
        return None
    settings = account.me().get("settings")
    access = str(settings.get("model_access")) if isinstance(settings, dict) else "auto"
    return access if access in ACCESS else "auto"


def task_next(row: dict[str, Any], session: dict[str, Any] | None = None, access: str | None = None) -> str | None:
    """The next step for a task row: why a `scheduling` task waits, or what fixes a `failed` one (KOR-67); `session` is
    its main session, whose `combination_detail` names what a pinned task is missing. A pinned task without an access
    gets the step of its pin (`CONNECT`), whichever of the two reasons names it, any other one the step of `access`
    (`ACCESS`), its owner's choice (`chosen_access`); to anybody but its owner (`FOREIGN`) either one waits for its
    owner's login (`OTHERS`). A task that an organization serves gets the step of that organization's subscriptions
    instead (`SERVED`)."""
    reason = row.get("state_reason")
    if row.get("state") == "scheduling":
        return WAITING.get(str(reason), REASONS["task_waiting"])
    if row.get("state") != "failed":
        return None
    if not _without_access(row, session):
        return REASONS["task_failed"]
    if row.get("serving_org_id") is not None:
        return SERVED
    pinned = row.get("combination")
    if isinstance(pinned, dict):
        step = CONNECT.get((str(pinned.get("provider_family")), str(pinned.get("access_kind"))))
    else:
        step = OTHERS if access is None else ACCESS.get(access, OTHERS)
    if step is None:
        return REASONS["task_failed"]
    return OTHERS if access == FOREIGN else step


def finding(check: str, reason: str) -> dict[str, str]:
    return {"check": check, "reason": reason, "next": REASONS[reason]}


def _expired(body: dict[str, Any]) -> bool:
    """A checked login that must be made again: without a token, or with one that expired and that no device renews - it
    renews a login of `RENEWED` that holds its refresh token (`agent_runner.quota.renewal.renewable`). A token copied
    from a program's local login (`LOGIN_TOKEN`) always names its expiry; any other one without an expiry counts."""
    if "token" not in body:  # logged out: the record keeps its name and use and holds no login
        return True
    if "expires_at" not in body:
        return body.get("kind") == LOGIN_TOKEN
    if body.get("kind") == RENEWED and "refresh_token" in body:
        return False
    return parse_time(body["expires_at"]) <= datetime.now(UTC)


def _state(body: dict[str, Any] | None, *, serves: bool) -> str | None:
    """What keeps the login of one own record (`OwnRecord.login`) from serving a session (`STATES`), None when nothing
    does."""
    if body is None:
        return UNREADABLE
    if _expired(body):
        return EXPIRED
    return None if serves else UNUSED


def _logins(account: Account) -> list[dict[str, Any]]:
    """The findings of the own subscription logins (module docstring), none while one of them works. An unused one names
    its records (`subscription_ids`), since `subscriptions list` leaves out one before its first measurement."""
    from agent_platform import subscriptions  # noqa: PLC0415 - it reads the modules that import this one

    states = {entry.family: MISSING for entry in SUBSCRIPTIONS}
    unused: dict[str, list[str]] = {entry.family: [] for entry in SUBSCRIPTIONS}
    for record in subscriptions.own_records(account, BY_KIND):
        state = _state(record.login(), serves=record.serves())
        record.clear()
        if state is None:
            return []
        family = BY_KIND[record.kind].family
        states[family] = min(states[family], state, key=STATES.index)
        if state == UNUSED:
            unused[family].append(record.id)
    stored = {family: state for family, state in states.items() if state != MISSING}
    return [
        {
            **finding("credentials", f"{family}_{state}"),
            **({"subscription_ids": sorted(unused[family])} if state == UNUSED else {}),
        }
        for family, state in (stored or states).items()
    ]


def _credentials(account: Account, access: object, kinds: set[str]) -> list[dict[str, Any]]:
    """The findings of the model access the user's setting walks; the own records are opened only when it needs
    them."""
    keyed = bool(API_KEY_KINDS & kinds)
    if access == "api_key":
        return [] if keyed else [finding("credentials", "api_key_missing")]
    if access == "subscription" or (access == "auto" and not keyed):
        return _logins(account)
    return []


def _devices(account: Account) -> tuple[list[dict[str, str]], set[str]]:
    """The findings of the devices the user's requests can reach, and the IDs of those that are online."""
    answer = account.call("GET", "/v1/me/devices")
    devices = [item for item in answer.get("devices", []) if isinstance(item, dict)]
    online = {str(item.get("device_id")) for item in devices if item.get("online") is True}
    if not devices:
        return [finding("devices", "no_device")], online
    if not online:
        return [finding("devices", "device_offline")], online
    return [], online


def _time(value: object) -> datetime | None:
    """A time of the hub's answer, None when it is not one."""
    try:
        return parse_time(value)
    except CryptoError:
        return None


def _listed(answer: dict[str, Any]) -> list[tuple[datetime, dict[str, Any], list[Any]]]:
    """`(created, session, transitions)` of each session of the task answer; rows that do not have the contract's form
    are left out."""
    listed = answer.get("sessions")
    found: list[tuple[datetime, dict[str, Any], list[Any]]] = []
    for item in listed if isinstance(listed, list) else []:
        session = item.get("session") if isinstance(item, dict) else None
        created = _time(session.get("created_at")) if isinstance(session, dict) else None
        if created is not None:
            transitions = item.get("transitions")
            found.append((created, cast(dict[str, Any], session), transitions if isinstance(transitions, list) else []))
    return found


def _entered(transitions: list[Any], state: object) -> datetime | None:
    """The time of the newest transition into `state`, None without one."""
    times = [_time(row.get("at")) for row in transitions if isinstance(row, dict) and row.get("state") == state]
    return max((at for at in times if at is not None), default=None)


def start_stuck(answer: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    """The finding of the session of the task answer, the main one or a subagent, that is on its way to its first turn
    longer than the limit of its state (`START_LIMITS`), the longest waiting one of several; None without one (module
    docstring). An ended session is in no such state, and one of an earlier main session has ended."""
    slow: list[tuple[datetime, dict[str, Any]]] = []
    for created, session, transitions in _listed(answer):
        limit = START_LIMITS.get(str(session.get("state")))
        since = _entered(transitions, session.get("state")) or created
        if limit is not None and (now - since).total_seconds() > limit:
            slow.append((since, session))
    if not slow:
        return None
    since, session = min(slow, key=lambda entry: entry[0])
    queued = session.get("state") == REQUESTED and session.get("device_id") is None
    return {
        **finding("task", "session_queued" if queued else "session_start_stuck"),
        "session_id": session.get("session_id"),
        "agent_path": session.get("agent_path"),
        "state": session.get("state"),
        "since": since.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "age_seconds": int((now - since).total_seconds()),
    }


def resume_stuck(answer: dict[str, Any], now: datetime) -> bool:
    """A session of the task answer, the main one or a subagent, is `resuming` since more than `STUCK_SECONDS` (module
    docstring). One whose answer names no transition into it is left out: its creation says nothing about its resume."""
    for _created, session, transitions in _listed(answer):
        since = _entered(transitions, RESUMING) if session.get("state") == RESUMING else None
        if since is not None and (now - since).total_seconds() > STUCK_SECONDS:
            return True
    return False


def start_undecided(answer: dict[str, Any], online: set[str], now: datetime) -> bool:
    """A session of the task answer is `requested` for more than `UNDECIDED_SECONDS` although one of the devices
    `online` has it, or without a device while neither it nor its task names a reason (module docstring). An automatic
    attempt counts from its time (`recovery_not_before`) on."""
    found = answer.get("task")
    row = found if isinstance(found, dict) else {}
    reason = row.get("state_reason")
    for created, session, _transitions in _listed(answer):
        if session.get("state") != "requested":
            continue
        device, held = session.get("device_id"), _time(session.get("recovery_not_before"))
        due = created if device is not None or held is None else max(created, held)
        if (now - due).total_seconds() <= UNDECIDED_SECONDS:
            continue
        if device is None:
            main = session.get("parent_session_id") is None and session.get("state_reason") is None
            waits = reason is None or (reason == ATTEMPT and held is not None)
            if main and row.get("state") == "scheduling" and waits:
                return True
        elif device in online:
            return True
    return False


def starts_unmeasured(account: Account, me: dict[str, Any]) -> bool:
    """The alert rule `UNMEASURED_RULE` fires, for a platform admin (`ADMIN_ROLES`), to whom alone the hub names the
    state of its rules; an agent whose rights do not reach that far learns nothing of it."""
    from agent_platform import security  # noqa: PLC0415 - only a platform admin reads the rules

    roles = me.get("platform_roles")
    if not isinstance(roles, list) or not ADMIN_ROLES & {str(role) for role in roles}:
        return False
    try:
        rules = security.platform_alerts(account)["alerts"]
    except PlatformError as error:
        if error.fields.get("hub_error") != "forbidden":
            raise
        return False
    return any(rule.get("rule") == UNMEASURED_RULE and rule.get("state") == "firing" for rule in rules)


def decisions_late(me: dict[str, Any], now: datetime) -> bool:
    """`GET /v1/me` names an access decision that is open for more than `DECISIONS_SECONDS` and has not failed (module
    docstring)."""
    found = me.get("access_decisions")
    if not isinstance(found, dict):
        return False
    pending, failed, oldest = found.get("pending"), found.get("failed"), _time(found.get("oldest_requested_at"))
    if not isinstance(pending, int) or not isinstance(failed, int) or oldest is None:
        return False
    return pending > failed and (now - oldest).total_seconds() > DECISIONS_SECONDS


def session_states(answer: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    """`(state, holds)` of each session of the task's answer (`GET /v1/tasks/{task}`), by its ID; `holds`: its
    `state_reason` is one of `HOLDING_REASONS`, the answer's attention record names its wait or hold
    (`HOLDING_RECORDS` with the session as `ref_id`), or the answer's `urgency_hold` names it - it holds its prompts on
    purpose. Malformed entries are left out."""
    record = answer.get("attention")
    held = record.get("ref_id") if isinstance(record, dict) and record.get("reason") in HOLDING_RECORDS else None
    hold = answer.get("urgency_hold")
    urgency = hold.get("session_id") if isinstance(hold, dict) else None
    found: dict[str, tuple[str, bool]] = {}
    listed = answer.get("sessions")
    for item in listed if isinstance(listed, list) else []:
        session = item.get("session") if isinstance(item, dict) else None
        if not isinstance(session, dict):
            continue
        session_id, state = session.get("session_id"), session.get("state")
        if isinstance(session_id, str) and isinstance(state, str):
            holds = session.get("state_reason") in HOLDING_REASONS or session_id in (held, urgency)
            found[session_id] = (state, holds)
    return found


def prompt_undelivered(queue: dict[str, Any], states: dict[str, tuple[str, bool]], now: datetime) -> bool:
    """The task's queue answer holds a prompt of a session in `TAKING` (`states`, by the row's `session_id`) that the
    hub marks `undelivered` for a reason of `STUCK_REASONS`, or that waits (`waiting`, its device online) for more than
    `PROMPT_WAIT_SECONDS` without a mark while its session does not hold its prompts on purpose (`HOLDING_REASONS`,
    `HOLDING_RECORDS`, `urgency_hold`) (module docstring); rows that do not have the contract's form are left out."""
    listed = queue.get("prompts")
    for item in listed if isinstance(listed, list) else []:
        if not isinstance(item, dict):
            continue
        state, holds = states.get(str(item.get("session_id")), ("", False))
        if state not in TAKING:
            continue  # a follow-up behind a running turn, or a session that starts or ends, waits on purpose
        mark = item.get("undelivered")
        if isinstance(mark, dict):
            if mark.get("reason") in STUCK_REASONS:
                return True
            continue  # the hub names an ordinary wait (`device_offline`, `session_held`, ...)
        if holds:
            continue  # a quota wait or a credit or budget stop holds the prompt on purpose (`session_held` later)
        received = _time(item.get("received_at"))
        waiting = item.get("state") == "waiting" and received is not None
        if waiting and (now - cast(datetime, received)).total_seconds() > PROMPT_WAIT_SECONDS:
            return True
    return False


def waits_of(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The parts of the task that wait or are unknown, the oldest first, as the hub names them on the task row (`waits`,
    contracts/changes/TASK-WAITS.md); empty from a hub of an older release."""
    listed = row.get("waits")
    return [dict(wait) for wait in listed if isinstance(wait, dict)] if isinstance(listed, list) else []


def hub_next(answer: dict[str, Any]) -> object:
    """What the hub does next with the task, as its attention record in the task answer stores it (ADR-4783); None
    without a record of this task and from an older hub."""
    record, row = answer.get("attention"), answer.get("task")
    if isinstance(record, dict) and isinstance(row, dict) and record.get("task_id") == row.get("task_id"):
        return record.get("hub_next")
    return None


def _refused(answer: dict[str, Any]) -> dict[str, Any] | None:
    """The finding of a task that stands still because the model provider refused a turn (module docstring), None for
    any other: `task_continues` with the `retry_at` of the next try, or `task_needs_person`; `cause` is the reason of
    the stop, of the task or else of the session that reported it (a subagent's; null when none names it)."""
    from agent_platform import tasks  # noqa: PLC0415 - it reads the modules that import this one

    row = answer["task"]
    stop = tasks.provider_stop(answer)
    record = answer.get("attention")
    named = tasks.record_field(row, record, "reason")
    if named == tasks.ACCESS_MISSING:  # what holds a subagent now, not the refusal before it (ADR-4686)
        missing = tasks.MODEL_ACCESS_STOP
        return {**finding("task", "task_needs_person"), "next": REFUSED[missing], "cause": missing}
    if named == tasks.MODEL_RETRY and hub_next(answer) == "unknown":
        return None  # the computer that continues the turn is silent: nobody knows whether it goes on (`STANDS`)
    if named in STANDING or (stop is None and named not in (tasks.MODEL_RETRY, tasks.MODEL_REFUSED)):
        return None  # a silent computer: unknown whether the turn goes on (`_recorded`)
    if stop is not None:
        cause, retry_at, continues = stop["reason"], stop["retry_at"], stop["continues"]
        until = cast(dict[str, Any], record).get("wait_until") if named == tasks.QUOTA_WAIT else None
        if not continues and isinstance(until, str) and cause != CREDIT_STOP:
            # the session got an access that waits for quota: the turn goes on with it, and no person has to act
            retry_at, continues = until, True
    else:  # a subagent's turn was refused: the task's own row names no stop
        reasons = [session.get("state_reason") for _created, session, _transitions in _listed(answer)]
        cause = next((reason for reason in reasons if reason in tasks.MODEL_STOPS), None)
        until = cast(dict[str, Any], record).get("wait_until")
        retry_at = until if isinstance(until, str) else None
        continues = named == tasks.MODEL_RETRY
    if continues:
        return {**finding("task", "task_continues"), "cause": cause, "retry_at": retry_at}
    step = REFUSED.get(str(cause), REASONS["task_needs_person"])
    return {**finding("task", "task_needs_person"), "next": step, "cause": cause}


def _open(account: Account, task: str, answer: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """The finding of an open task that has a place: a start that does not finish, a prompt that does not arrive, a
    resume that does not finish, a pull request nobody moves on (`STANDING`) or an agent the hub is waking or could not
    wake (`WAKE_RECORDS`), both with the record's `since`, else what its state says (`_OF_STATE`) or, of a task that
    rests, asks a person or depends on a silent device, its record (`STANDS`), with everything of it that waits."""
    now = datetime.now(UTC)
    slow = start_stuck(answer, now)
    if slow is not None:
        return slow
    queue = account.call("GET", f"/v1/tasks/{segment(task)}/queue")
    if prompt_undelivered(queue, session_states(answer), now):
        return finding("task", "prompt_undelivered")
    if resume_stuck(answer, now):
        return finding("task", "session_resume_stuck")
    refused = _refused(answer)
    if refused is not None:
        return refused
    record = answer.get("attention")
    reason = str(record.get("reason")) if isinstance(record, dict) else ""
    standing = reason if reason in STANDING else WAKE_RECORDS.get(reason)
    if standing is not None:
        since = cast(dict[str, Any], record).get("since")
        return {**finding("task", standing), **({} if _time(since) is None else {"since": str(since)})}
    waits, state, step = waits_of(row), str(row["state"]), str(hub_next(answer))
    unreported = state == "unknown" and row.get("state_reason") == UNREPORTED
    named = UNREPORTED if unreported else _OF_STATE[state]
    if state == "idle" or (state != "unknown" and step in ("person", "unknown")):
        named = STANDS.get(step, named)
    return {**finding("task", named), **({"waits": waits} if waits else {})}


def unfinished_beside(answer: dict[str, Any]) -> bool:
    """The attention record of the task answer names a failure and says beside it that the platform's wakes for an open
    pull request are used up (ADR-1517 section 10)."""
    record = answer.get("attention")
    return isinstance(record, dict) and record.get("pulls_unfinished") is True


def _task(account: Account, task: str, online: set[str]) -> list[dict[str, Any]]:
    """The findings of the task and, of a failed one whose wakes are used up, that one after them."""
    answer = account.call("GET", f"/v1/tasks/{segment(task)}")
    beside = [finding("task", "pulls_unfinished")] if unfinished_beside(answer) else []
    return [*_of(account, task, answer, online), *beside]


def _of(account: Account, task: str, answer: dict[str, Any], online: set[str]) -> list[dict[str, Any]]:
    """The findings of the task's state."""
    found_row = answer.get("task")
    row: dict[str, Any] = found_row if isinstance(found_row, dict) else {}
    state = row.get("state")
    transitions = answer.get("transitions")
    last = transitions[-1] if isinstance(transitions, list) and transitions else {}
    reason = last.get("reason") if isinstance(last, dict) else None
    if state == "failed":
        return [finding("task", "task_failed")]
    if state == "closed":
        return [finding("task", "task_closed")]
    undecided = start_undecided(answer, online, datetime.now(UTC))
    if state in _OF_STATE:
        return [finding("task", "session_start_undecided")] if undecided else [_open(account, task, answer, row)]
    waiting = row.get("state_reason") if state == "scheduling" else None
    if undecided and waiting in {None, ATTEMPT}:
        return [finding("task", "session_start_undecided")]
    named = next((found for found in (waiting, reason) if isinstance(found, str) and found in WAITING), "task_waiting")
    slow = start_stuck(answer, datetime.now(UTC))
    return [finding("task", named), *([] if slow is None else [slow])]


def diagnose(account: Account, task: str | None) -> dict[str, Any]:
    me = account.me()
    findings: list[dict[str, Any]] = []
    if not me.get("orgs"):
        findings.append(finding("organizations", "no_org"))
    settings = me.get("settings")
    access = settings.get("model_access") if isinstance(settings, dict) else None
    listed = account.call("GET", "/v1/me/credentials").get("credentials", [])
    kinds = {str(item.get("kind")) for item in listed if isinstance(item, dict)}
    fallback = fallback_body(settings, None, None) or FALLBACK_DEFAULTS
    if access != "platform":
        found = _credentials(account, access, kinds)
        findings += [item for item in found if not (fallback["own_to_dfx"] and item["reason"] in LOGIN_REASONS)]
    devices, online = _devices(account)
    findings += devices
    if decisions_late(me, datetime.now(UTC)):
        findings.append(finding("access", "access_decisions_late"))
    if starts_unmeasured(account, me):
        findings.append(finding("platform", "starts_unmeasured"))
    if task is not None:
        try:
            findings += _task(account, task, online)
        except PlatformError as error:
            if error.fields.get("hub_error") != "not_found":
                raise
            raise PlatformError("invalid_argument", hub_error="not_found") from None
    ok = all(item["reason"] in HEALTHY for item in findings)
    return {"healthy": ok, "model_access": access, "findings": findings}
