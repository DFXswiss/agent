"""The sections `vm_class`, `default_cpus`, `session_vm_order`, `test_rule`, `question_rule`, `warm_pool`,
`run_vm_lifetime`,
`sessions`, `pending_prompts`, `delivered_prompt_event_ids`, `prompt_queue` and `restore_reports` of
`GET /v1/device/state`
(03-api.md section 6.1, ADR-027 section 4: `<area>/device_state.py:SECTION`).

- `session_vm_order` (ADR-1872): the hub's decision which running session VMs of the device take a new session of a
  workgroup and in which order, by its soft target of open sessions (`agent_hub.placement.density`: per workgroup
  `{order, withheld}`, one statement for the whole device, only while the device has a session in `sessions`; empty
  otherwise). The runner takes its running VMs in that order through its room check; `withheld` is always empty, because
  no running VM is kept from a new session (ADR-3028, `agent_runner.vm.lifecycle`); an older runner reads past the field
  and keeps the order by VM ID.

- `vm_class`: the stored class of the requesting device (`agent_hub.vm_size.class_sql`: derived once from its chip,
  set by a platform operator, `agent_hub.platform.vm_class`): the size table of the VMs it creates
  (`contracts/vm/packages.json`); null for a device without a class, which gets no new VM; every session also
  names it next to `vm_cpus`.

- `test_rule` (ADR-1594): the commands that run tests (`agent_hub.sessions.test_rule.rule`), which the runner sends to
  a test VM of `test.run` instead of running them in the development VM of `workvm_exec`; null while the switch
  `tests_in_run_vm` is off.

- `question_rule` (ADR-2194): the closed list of what only a person can do
  (`agent_hub.sessions.question_rule.rule`), which the runner and the guest apply to the questions of a main session;
  null while the switch `work_through` is off. An older runner reads past the field.

- `warm_pool` (ADR-1824): whether the device keeps warm reserve VMs - its warm session VM and its warm work VMs -
  before any demand: the switch `warm_vm_pool` of the hub's environment (`src/agent_hub/features.json`). False: the
  device creates a VM only for a request and gives back the ready reserve VMs it holds; the runner reads an absent
  field as false. A constant of the configuration: no statement reads it.

- `work_max_cpus` (ADR-1836): the most cores of an ordinary work VM (`agent_hub.sessions.work_cap`), 1 while the switch
  `work_vm_one_core` is on, else null, and `work_cap_scopes`, the scopes it holds for (null while off);
  `report_vm_purpose` (always true): this hub takes the purpose of a work VM in its
  metric samples.
- `work_start_scope` (always true): this hub takes the scope of a work start and names it in the orders of a placement
  (`agent_hub.sessions.work_cap.WORK_START_SCOPE`, contracts/changes/ML-18-PLACED-VM-SCOPE.md).
- `run_vm_lifetime` (ADR-1849): the hard lifetime of a test or CI VM from its allocation and its windows for the output
  and the deletion (`agent_hub.sessions.run_lifetime.policy`); null while the switch `run_vm_lifetime` is off.
- `test_run_files` (ADR-2488): the limits of the result files of a test run and how long they are kept
  (`agent_hub.sessions.run_files.policy`); null while the switch `test_run_files` is off.

- `transition_resets` (always true): this hub takes null for `model_id` and `agent_version` of a `session_transition`
  as "none any more" (`agent_hub.sessions.transitions`); a device leaves the two fields out for a hub without it.
- `starts_ahead` (always true): this hub takes the steps of a start ahead of the device's outbox
  (`agent_hub.outbox.ahead`, ADR-048); a device sends none ahead to a hub without it.
- `start_steps_ahead` (always true): this hub takes the steps after `vm_ready` the same way, up to `prompt_delivering`
  or the `failed` of the start; a device sends only `vm_assigning` and `vm_ready` ahead to a hub without it.

- `review2_models` (ADR-1882): the hub's decision of the Review 2 model of every base of the approval policy that names
  a preferred one (`agent_hub.sessions.review2`), which the device's gates take instead of deciding it.
- `review2_fallbacks` (ADR-1882 amendment of 2026-12-23): per task of the device's sessions whose Review 2 fell back to
  the base's model, the newest reason and the models (`agent_hub.agents.review2_fallback.of_tasks`).
- `review2_task_models` (ADR-1882 second amendment of 2026-12-23): per task of the device's sessions none of whose
  accesses can start a preferred Review 2 model in effect, `{preferred: model}` - the base's model the hub decided for
  the task's pull requests (`agent_hub.agents.review2_fallback.task_models`), which `github.get_pull_request` names;
  read with `review2_fallbacks` in one statement (`review2_fallback.of_tasks_and_models`), so the request runs a
  statement more only for tasks without a primary and an own record (`review2_fallback._unstartable`, ADR-1191).

- `sessions`: every session placed on the device that has not ended (`stopped`/`failed` are left out: the runner
  stops local sessions that are not desired) in a workgroup the device is still assigned to, oldest first, with the
  owner's model preference (`user_settings`, default `auto`). `model_id_pref` is the model a child's
  `subagent.request` asked for - or the hub chose for it, the executor model of a subagent of an orchestrator task at
  any depth whose request named no model (`session.requested_model`, ADR-818 section 5, ADR-1012 section 4) -, else,
  for a child that took it, the model of its owner's setting for subagents (`session.subagent_setting_model`,
  ADR-1032 sections 2 and 5: before the task's model), else
  the task's model when one is chosen for the task (`task.model_id`, KONZEPT E-65, ADR-641 section 2);
  `model_required: true` (the session runs only on an access whose catalog allows it) only for a model a person
  chose - the request's `model_id`, the model of the owner's setting for subagents or a person's model of the
  task -, never for the executor model or a role model,
  which the hub chose (`access.REQUIRED_MODEL`, ADR-1012 section 4: a preference); else - for a child whose parent
  runs on another device - the model its parent runs on (`hub.session.model_id`, as the parent's device reported it;
  not required, ADR-631 section 7), else the owner's default model. `binding` `{family, model_id}` once the session is
  bound (ADR-791: `bound_family`/`bound_model_id`, set by the hub with its first order of a model access that a
  runner carries out, `agent_hub.models.access.bind`, ADR-818 section 11, else by its first transition that reported
  a model access), else the binding of the session it continues after a device failure or a failed attempt
  (`failover_of`), else - for a child whose parent runs on another device and for which neither a person chose the
  task's model (a role model counts as none, ADR-1012 section 4) nor its request (`requested_model`, ADR-818 section
  5) nor its owner's setting for subagents (ADR-1032) named a model - its parent's binding as the parent's own device
  state lists it (ADR-791 section
  2: the parent's own, else that of its `failover_of`; the hub decides the child's access within the parent's own
  binding, `agent_hub.models.access.BOUND_FAMILY`, which a parent that requests a child always has), absent while
  none is bound: the runner then serves the session only from
  that family and on that model, whatever the preferences say. A local child is bound to its parent's binding by the
  hub's first order (`agent_hub.models.access.bind`). A child whose request named a `model_id`
  keeps that model as a required model on its device, which drops a listed binding
  (`agent_runner.prompts.resume.requested`, also after a resume). A main session names
  - `resume_from`: the task's previous main session when it had ended (`stopped`/`failed`) by the time the new one
    was created, **on any device** (a session still `stopping` is never resumed from); a session that ended before it
    ever worked with a reason meaning no agent ran in it - refused for lack of capacity (KOR-14), ended for the task's
    chosen model (`model_outdated`, ADR-641 section 2 as amended) or moved off a failed device while it still started
    (`device_failed`) or off a device not updated in time (`runner_not_updated`) - is skipped: the session before it
    counts, none for a new task (`agent_hub.sessions.derive.ran_no_agent_sql`, also
    `agent_hub.contexts.start_failures.refused`);
  - `context`: the newest complete context checkpoint of the task's main sessions `{object_id, session_id,
    created_at, size}` (`agent_hub.contexts.store.newest`) - for the successor of a session lost with its device the
    checkpoint the hub pinned at the move while it is complete (`session.restore_object`, ADR-087 section 3) -, from
    which the runner restores the same conversation
    on whatever VM or device it starts the session (03-api.md section 4.6.3, ADR-072 sections 5 and 7). Old runners
    ignore the field; without it a new runner reports the emergency path. A checkpoint whose restored start failed
    (`agent_hub.contexts.start_failures`) is not offered to the next main session and never after two such failures:
    the entry names `context_refused {object_id}` instead, on whichever device the session starts; `context` also
    names the provider `family` of its conversation when known, and a checkpoint whose conversation crossed families
    is offered to none (`context_refused {object_id, reason: "model_family"}`, ADR-791, `start_failures.conversation`),
    nor one whose own session failed `context_overflow` (`context_refused {object_id, reason: "context_overflow"}`,
    ADR-064 section 1a, `start_failures.overflowed`); the task's sessions that failed so are named in
    `overflowed_sessions` whatever is offered or refused (`start_failures.overflowed_sessions`), and the runner
    restores none of their checkpoints, cached ones included;
  - `pull_repos`, only when there is one, in every state: the repositories (lower-case `owner/name`) in which the task
    has an open pull request the hub knows (`agent_hub.sessions.pull_repos`: the open pull requests of the core
    repositories whose responsible task it is, read in one statement driven from the open pull requests), which the
    runner hands to every start and resume of the session, so a session on a new VM is not told to open a pull request
    its task has (`agent_guest.draftpr`); runner raise `PR-2444`.
- per session `vm {id, create}` (rule E-110, ADR-5880): the VM the device runs the session in, for a start, a start set
  up again, a resume, a subagent and a terminal alike: the one the hub named (`hub.session.named_vm_id`,
  `agent_hub.scheduler.vmnames`), or the VM an operator chose while the session has none yet. `create` is null for a VM
  that exists and holds the size and the image of a new one, which the device makes under this ID unless it has it. Null
  only without a decision: the device refuses such an entry (`decision_missing sessions.vm`). A VM known as deleted, or
  as another device's or another workgroup's, is none: the hub names the next one at once. `vm_id_pref` and
  `vm_dedicated` stay beside it for a runner that still chooses the VM itself;
- per session, only when set: the chosen VM of its task (`vm_id_pref`, ADR-075 section 6, while it is a live VM of the
  workgroup on this device and a platform operator's choice, `agent_hub.scheduler.load.task_pin`, rule E-78; a
  subagent has no such choice), else the running session VM the hub named for the session when it placed it
  (`hub.session.join_vm_id`, `agent_hub.scheduler.sessionvms`, ADR-3028), for a main session and a subagent, while that
  VM runs and the session's own VM is not known yet - a preference: the runner measures the VM before it takes it -
  and `task_closed: true` while its task is closed (the runner deletes
  the task's work VMs at once, ADR-080 section 5, and starts the wipe of the task from the device, ADR-776).
  `orchestrator_kept: true` on the main session of a hosted orchestrator's task (`hosted.keeps_on_suspend`, ADR-320
  section 4): a suspend keeps its orchestrator, so the runner's golden switch may pause it to move its VM; the runner
  starts such a session without a lifetime (`agent_runner.sessions.lifetime`, change of 2026-12-19).
  `orchestrator_gate {hold_s, since}` on that session while its orchestrator is active, or was revoked because its claim
  was lost (`hosted.prompt_gate`): how long the runner holds every prompt of the session while its present VM serves no
  confirmed claim (`agent_runner.orchestrator.gate`); an older runner reads past the field.
  `rest_at_limit: true` on every other main session: the hub's order that the session rests `suspended`, as after the
  idle suspend, when its unit's `RuntimeMaxSec` (8 h, 05-runner.md section 4.3) ends it between turns, instead of
  failing `agent_exited` with its subagents and its task's work VM (task 01a29fc0, four cases on 2026-12-22); the runner
  passes it to the guest in the start's limits (`agent_runner.sessions.lifetime`).
  `logs_read: true` once the hub ran a production log query for a session of the task that answered or has not
  finished (`hub.log_query`, outcome `ok` or none yet; ADR-775 section 3 as amended on 2026-12-23): the runner never
  starts, resumes or moves a session of that task outside the permitted provider families (the first program's family
  `claude` and the second program's family `openai` on their own access kinds,
  `agent_hub.agents.combinations.LOG_PROVIDERS`; never DFX access or another family). The record is never deleted (rule
  E-66), so the mark outlives the task's
  close, the runner's wipe of a closed task and a move to another device.
  `agent_program` while the session's task is pinned to a combination (`hub.task_combination`, ADR-1027 owner decision
  6): every session of the task - a start, a resume, a restart, a failover successor, a subagent - names that program,
  and the runner names it to the guest, which runs exactly it or refuses (`agent_runner.sessions.desired`).
  `program` with it for a further program (`agent_hub.agents.programs.state_entry`, rule E-76): the model the session
  runs (`model_id`: a subagent's requested model, its owner's subagent setting, its task's model, else the family's one,
  `programs.session_model`; null only for a family without one; `model_id_pref` and `model_required` follow it, never
  the owner's default of the first program), the family's allow-list (`models_allowed`) and the tool lists
  (`permitted_kinds`, `disabled_tools`) - the runner carries them to the relay form and the guest's start.
  `vm_new_allowed` is no longer sent: no fixed number of VMs per workgroup exists (ADR-075 addendum 2; absent means
  true). `vm_dedicated: true` for every session of a test workgroup (`hub.wg_vm_policy.vm_per_task`, ADR-112: the
  runner runs the task in a fresh VM of its own and deletes it after the task) - such a session gets no `vm_id_pref`
  (a chosen VM would be shared);
- per session, always: `github_identity` / `task_github_identity`, the GitHub identities chosen for the session and its
  task (ADR-078 section 3, null without a choice); `fallback`, the owner's crossing rules of model access
  (`{own_to_dfx, operator_to_platform}`, defaults false/true without settings), `model_consent`, the task's
  consent to DFX access (ADR-081 sections 1 and 5, KOR-50), and `vm_cpus`, the size of the session VM of the session's
  workgroup in packages of 1 core and 2 GiB (`hub.wg.session_vm_cpus`, 13-work-vm.md section 2): a new workgroup VM
  gets exactly that size, a running one keeps its size and its sessions until it is replaced;
- per session, only when the hub decided it: `access`, the access order of the session (KONZEPT E-73, ADR-818 section
  5; `agent_hub.models.access.orders`): the model access the hub chose for it - `{seq, kind, source, subscription_id |
  file, wait, cause}` -, which a runner that announced `model.access_order` carries out; an older runner reads past it.
- per session, only when set: `interrupt_at`, the hub time of the newest interrupt accepted during the current turn of
  a `working` session, while that turn lasts (`agent_hub.sessions.controls`): the runner carries it out even when the
  hint `session.control` was lost. A stop needs no field: the session is listed `stopping`.
- per main session, while its mark `release_requested` is open and unanswered (ADR-631, ADR-953; no gate since
  ADR-1284): `release {reason, within_s, cut, prompt_event_id?}`, the request to release it so that its task
  moves to a device with room (ADR-631 section 3, `agent_hub.capacity.marks.listing`).
- `pending_prompts` / `delivered_prompt_event_ids`: the prompt routing of `agent_hub.sessions.prompts` for the main
  sessions in `sessions` (pending only while the session is not `stopping` and the hub does not hold its prompts back
  for a move, `agent_hub.capacity.marks.held`, nor for a device below the minimum runner version: KONZEPT E-89, a
  session there that has started gets no new prompt and no open `child_prompts`, `runner_version.withheld`).
- `prompt_queue` (KOR-46, ADR-083 sections 1 and 3), always sent: among `pending_prompts`, `via_agent` the prompts the
  hub received from their author's agent (the runner's sender line names it) and `withdrawn` those whose author asked
  to withdraw them and whose withdrawal the device has not confirmed yet (the runner withdraws a prompt that has not
  reached the guest and reports `session.prompt_withdrawn`). Its presence tells a runner that this hub takes
  `triggered_by` and `session.prompt_withdrawn`.
- `restore_reports: true`, always sent: this hub reads `restored_object` of a failed `session_transition`
  (`agent_hub.contexts.start_failures`).
- per child whose parent runs on another device (ADR-631 section 7, `agent_hub.operations.remote.placed`):
  `parent_elsewhere: true`, while some are open `child_prompts`, its instructions the device has neither accepted nor
  refused yet while their operation is `accepted` or `executing` (never a `subagent.stop`, at most `LIST_MAX`), and
  `jobs: true` while the hub keeps a job of it reported running (`agent_hub.operations.remote.with_jobs`), and to a
  device that announced `subagent.retry` `retry_of` of the hub's next attempt of a refused child
  (`agent_hub.sessions.child_retry`): the first child of the chain, whose ID the parent's instructions name. A child
  the hub placed on its parent's own device after its registration carries `child_prompts` and `retry_of` alike,
  without `parent_elsewhere`, only to a device that announced `subagent.beside` (ADR-2928).
- `parent_rests: true` on a `suspended` child, wherever its parent runs, while its parent and every ancestor rest and
  nothing keeps them (`agent_hub.operations.resting`, ADR-093 addendum PR-4761): the hub's word that nobody is about to
  instruct the child, with which its device ends it before an outdated VM moves although it does not know the parent
  (05-runner.md section 3.6 step 0); an older runner reads past the field and keeps the VM.
- `jobs_below: true` on a `suspended` child while a job is reported running for a session at any depth below it, on
  whatever device (`agent_hub.operations.resting.jobs_below`, ADR-093 addendum PR-5503): the end of the child would end
  that session and its job, so its device keeps it; `parent_rests` is then left out. An older runner reads past it.
- per session, only when an area registers it (ADR-820, work package WP-00): the fields of
  `<area>/session_decisions.py:FIELDS` (`agent_hub.device.decisions.session_fields`), each read once for all entries.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID

from agent_hub import vm_size
from agent_hub.agents import hosted, programs, review2_fallback, session_decisions, session_types
from agent_hub.capacity import marks
from agent_hub.central import relay
from agent_hub.contexts import start_failures
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.device import decisions, runner_version
from agent_hub.device import row as device_row
from agent_hub.device.features import SUBAGENT_BESIDE, SUBAGENT_RETRY
from agent_hub.device.state import Section, StateRequest
from agent_hub.features import WARM_VM_POOL
from agent_hub.models import access
from agent_hub.operations import remote, resting
from agent_hub.placement import density
from agent_hub.scheduler import load, settings, vmnames
from agent_hub.sessions import (
    controls,
    prompts,
    pull_repos,
    question_rule,
    review2,
    run_files,
    run_lifetime,
    test_rule,
    work_cap,
)
from agent_hub.sessions.derive import STOPPING, SUSPENDED, ran_no_agent_sql

LOGS_READ_OUTCOME = "ok"
"""The outcome of a `hub.log_query` attempt whose lines reached the session; an attempt without an outcome yet (it runs,
or its hub restarted before it finished) counts as well, one that ended otherwise does not (module docstring)."""
TRANSITION_RESETS = "transition_resets"
"""The field of the device state that says this hub takes null in a `session_transition` (module docstring)."""
STARTS_AHEAD = "starts_ahead"
"""The field that says this hub takes the steps of a start ahead of the outbox (module docstring)."""
START_STEPS_AHEAD = "start_steps_ahead"
"""The field that says it takes those after `vm_ready` as well (module docstring)."""
SETTING_MODEL = access.SETTING_MODEL
"""SQL over a session `s`: the model of its owner's setting for subagents the hub kept with a child (ADR-1032), the
column the hub's decision reads (`agent_hub.models.access.DECIDED_MODEL`)."""
PARENT_MODEL = (
    "(SELECT p.model_id FROM hub.session p"
    " WHERE p.id = s.parent_session_id AND p.device_id IS DISTINCT FROM s.device_id)"
)
"""SQL over a session `s`: the model its parent runs on when that parent runs on another device (a child placed
elsewhere, `agent_hub.operations.remote.ELSEWHERE`), else NULL (module docstring)."""
BINDING_OF = (
    "WHEN s.bound_family IS NOT NULL THEN s.bound_family WHEN f.bound_family IS NOT NULL THEN f.bound_family"
    " WHEN ps.bound_family IS NOT NULL THEN ps.bound_family ELSE pf.bound_family"
)
"""The `CASE` branches of the family of `binding` of a session `s` (module docstring): its own, else that of the
session it continues (`f`, `failover_of`), else - for a child placed on another device than its parent for which
neither its request nor its owner's setting for subagents (ADR-1032) named a model nor a person chose the task's (a
role model blocks nothing, ADR-1012 section 4; `ps`) - its parent's own, else that of the session its parent
continues (`pf`); NULL while none is bound."""
BINDING_MODEL_OF = (
    "WHEN s.bound_family IS NOT NULL THEN s.bound_model_id WHEN f.bound_family IS NOT NULL THEN f.bound_model_id"
    " WHEN ps.bound_family IS NOT NULL THEN ps.bound_model_id ELSE pf.bound_model_id"
)
"""The `CASE` branches of the model of that `binding`, from the same session as `BINDING_OF`."""


RESUME_FROM_SQL = (
    "SELECT s.id::text, p.id::text, p.ended_at IS NOT NULL AND p.ended_at <= s.created_at"
    " FROM unnest(%s::uuid[], %s::uuid[]) AS w(id, task_id) JOIN hub.session s ON s.id = w.id AND s.task_id = w.task_id"
    " CROSS JOIN LATERAL (SELECT p.id, p.ended_at FROM hub.session p WHERE p.task_id = s.task_id AND p.depth = 0"
    f" AND (p.created_at, p.id) < (s.created_at, s.id) AND NOT {ran_no_agent_sql('p')}"
    " ORDER BY p.created_at DESC, p.id DESC LIMIT 1) p"
)
"""`resume_from` of the main sessions (module docstring): per session the task's newest main session before it that
did not end without an agent, named when it had ended by the time the session was created."""
CHAINS_SQL = "SELECT id::text, retry_of::text FROM hub.session WHERE id = ANY(%s::uuid[]) AND retry_of IS NOT NULL"
"""`retry_of` of each child placed here that is the hub's next attempt of a refused child
(`agent_hub.sessions.child_retry`): the first child of the chain, whose ID the parent's instructions name; only for a
device that announced `subagent.retry` (an older runner refuses the field)."""


@dataclass(frozen=True)
class _Placed:
    """What the device gets of its children the hub placed itself (`_name_placed`)."""

    found: dict[str, tuple[bool, list[dict[str, Any]]]]
    """Per child whether its parent runs on another device, and its open instructions (`remote.handed`)."""
    running: set[str]
    """Those with a job reported running (`remote.with_jobs`)."""
    chains: dict[str, str]
    """`retry_of` by child (`CHAINS_SQL`)."""


@dataclass(frozen=True)
class _Mains:
    """What the entries of the main sessions name, read for all of them at once (ADR-1191: one read per session and
    field took about 40 ms for a device with 30 tasks)."""

    kept: dict[str, dict[str, Any] | None]
    """`orchestrator_kept`: the main sessions of a hosted orchestrator, each with its `orchestrator_gate` or None
    (`hosted.kept_on_suspend`)."""
    resumed: dict[str, str]
    """`resume_from` by session (`RESUME_FROM_SQL`)."""
    overflowed: dict[str, list[str]]
    """`overflowed_sessions` by task (`start_failures.overflowed_sessions_of`)."""
    offers: dict[str, start_failures.Offer]
    """`context` / `context_refused` by session (`start_failures.offered_many`: one read per session and question took
    13,944 statements in 21 requests of a device with 664 main sessions)."""
    pinned: set[UUID]
    """`vm_id_pref`: the tasks whose stored VM an operator chose (`load.pinned_tasks`)."""


def _resume_read(mains: Sequence[tuple[str, str]]) -> kept.Read:
    """The read of `resume_from` of the main sessions `(session, task)`."""
    return kept.Read(
        RESUME_FROM_SQL,
        (uuid_array(session for session, _task in mains), uuid_array(task for _session, task in mains)),
    )


def _chosen_vm_tasks(rows: list[tuple[Any, ...]]) -> list[UUID]:
    """The tasks with a stored VM: SESSIONS_SQL names one (`row[10]`) for a main session only, and a dedicated VM
    (`row[18]`) needs none."""
    return [row[1] for row in rows if row[10] is not None and not row[18]]


def _mains(request: StateRequest, rows: list[tuple[Any, ...]], offers: dict[str, start_failures.Offer]) -> _Mains:
    mains = [(str(row[0]), str(row[1])) for row in rows if row[6] == 0]
    if not mains:  # no main session: every read below is of an empty list (ADR-1191, V1)
        return _Mains(kept={}, resumed={}, overflowed={}, offers={}, pinned=set())
    return _Mains(
        pinned=load.pinned_tasks(request.connection, _chosen_vm_tasks(rows)),
        kept=hosted.kept_on_suspend(request.connection, [session for session, _task in mains]),
        resumed={str(row[0]): str(row[1]) for row in kept.rows(request.connection, _resume_read(mains)) if row[2]},
        overflowed=start_failures.overflowed_sessions_of(request.connection, sorted({task for _s, task in mains})),
        offers=offers,
    )


@dataclass(frozen=True)
class _InRounds:
    """What the sessions need several dependent reads for, read side by side (`_together`)."""

    offers: dict[str, start_failures.Offer]
    """`context` / `context_refused` by main session (`start_failures.offering`)."""
    routed: dict[str, prompts.Routed]
    """The prompts of each main session (`prompts.routing_in_rounds`)."""
    placed: _Placed
    """What the device gets of the children the hub placed (`_placing`)."""


def _together(request: StateRequest, rows: list[tuple[Any, ...]]) -> _InRounds:
    """Read what the entries of the device's sessions `rows` need together instead of one area after the other: each
    wait for the database gives up the interpreter and has to get it back, which takes the longer the more the hub's
    process computes beside (ADR-1191, V1: about thirty waits per request before). The reads without a condition on
    another one go out first; the functions of the areas then find their rows (`agent_hub.db.kept.rows`)."""
    sessions = [str(row[0]) for row in rows]
    mains = [(str(row[0]), str(row[1])) for row in rows if row[6] == 0]
    main_ids = [session for session, _task in mains]
    ahead = []
    if rows:
        ahead += [
            access.orders_read(sessions),
            density.facts_read(request.device_id, request.now),
            review2_fallback.of_tasks_and_models_read([row[1] for row in rows]),
        ]
        if request.announced(relay.RUNNER_FEATURE):
            ahead += relay.grant_reads(sessions)
    interruptible = [str(row[0]) for row in rows if row[4] in controls.INTERRUPTIBLE]
    if interruptible:
        ahead.append(controls.pending_interrupts_read(interruptible))
    if mains:
        ahead += [
            _resume_read(mains),
            hosted.kept_on_suspend_read(main_ids),
            start_failures.overflowed_read(sorted({task for _session, task in mains})),
            marks.listing_read(main_ids),
            marks.held_read(main_ids),
            pull_repos.of_tasks_read({str(row[2]) for row in rows if row[6] == 0}),
        ]
    typed = sorted({str(row[1]) for row in rows if session_decisions.asks(row[6], row[23])})
    if typed:
        ahead.append(session_types.types_read(typed))
    chosen = _chosen_vm_tasks(rows)
    if chosen:
        ahead.append(load.pinned_tasks_read(chosen))
    suspended = [str(row[0]) for row in rows if row[6] > 0 and row[4] == SUSPENDED]
    if suspended:
        ahead += [resting.resting_read(suspended), resting.jobs_below_read(suspended)]
    offers, routed, placed = kept.rounds(
        request.connection,
        [
            start_failures.offering(
                request.config.model_catalog, [(str(row[1]), str(row[0]), row[17]) for row in rows if row[6] == 0]
            ),
            prompts.routing_in_rounds(main_ids),
            _placing(request, [str(row[0]) for row in rows if row[6] > 0]),
        ],
        ahead,
    )
    return _InRounds(offers=offers, routed=routed, placed=placed)


def _interrupts(request: StateRequest, sessions: list[dict[str, Any]]) -> None:
    """`interrupt_at` of each session with an interrupt that has not taken effect (module docstring)."""
    interruptible = [item["session_id"] for item in sessions if item["state"] in controls.INTERRUPTIBLE]
    if not interruptible:  # no session that can take an interrupt: nothing to read
        return
    found = controls.pending_interrupts(request.connection, interruptible)
    for item in sessions:
        if item["session_id"] in found:
            item["interrupt_at"] = format_time(found[item["session_id"]])


def _orders(request: StateRequest, sessions: list[dict[str, Any]]) -> None:
    """`access` of each session the hub decided the model access of (module docstring)."""
    found = access.orders(request.connection, [item["session_id"] for item in sessions])
    # the sealed grant of the central model relay for the boot key the device reported last (ADR-538 section 3a)
    grants = relay.grants_for(
        request.connection,
        request.device_id,
        [item["session_id"] for item in sessions],
        request.config.platform_root_key,
        relay.Online(request.now, request.config.device_online_seconds),
    )
    for item in sessions:
        if item["session_id"] in found:
            item["access"] = found[item["session_id"]]
        if item["session_id"] in grants:
            item["relay"] = grants[item["session_id"]]


def _placing(request: StateRequest, children: list[str]) -> kept.Asking[_Placed]:
    """`_Placed` of the device's `children` in rounds (`agent_hub.db.kept.rounds`): those the hub placed itself, their
    instructions, then their jobs and `retry_of`."""
    if not children:  # no child here: every read below is of an empty list (ADR-1191, V1)
        return _Placed({}, set(), {})
    beside = request.announced(SUBAGENT_BESIDE)
    handed = yield from remote.handing(children)
    found = {child: item for child, item in handed.items() if item[0] or beside}
    if not found:  # no child the hub placed itself
        return _Placed({}, set(), {})
    chained = [] if not request.announced(SUBAGENT_RETRY) else [kept.Read(CHAINS_SQL, (list(found),))]
    running, *chains = yield [remote.with_jobs_read(list(found)), *chained]
    return _Placed(
        found, {str(row[0]) for row in running}, {str(row[0]): str(row[1]) for rows in chains for row in rows}
    )


def _name_placed(placed: _Placed, sessions: list[dict[str, Any]], below: bool) -> None:
    """`parent_elsewhere` and `child_prompts` of each child whose parent runs on another device (module docstring), and
    `child_prompts` alone of a child the hub placed beside its parent, for a device that starts one
    (`subagent.beside`); no `child_prompts` while they are withheld (`agent_hub.device.runner_version.withheld`)."""
    for item in sessions:
        if item["session_id"] not in placed.found:
            continue
        apart, prompts_of = placed.found[item["session_id"]]
        if apart:
            item["parent_elsewhere"] = True
        if prompts_of and not runner_version.withheld(below, item["state"]):
            item["child_prompts"] = prompts_of
        if item["session_id"] in placed.running:
            item["jobs"] = True
        if item["session_id"] in placed.chains:
            item["retry_of"] = placed.chains[item["session_id"]]


def _resting(request: StateRequest, sessions: list[dict[str, Any]], routed: Mapping[str, prompts.Routed]) -> None:
    """`jobs_below` of each suspended child with a job running below it, and `parent_rests` of each other one whose
    parent rests (module docstring); without a suspended child nothing is read."""
    children = [item["session_id"] for item in sessions if item["depth"] > 0 and item["state"] == SUSPENDED]
    found = resting.of(request.connection, children, routed)
    busy = resting.jobs_below(request.connection, children)
    for item in sessions:
        if item["session_id"] in busy:
            item["jobs_below"] = True
        elif item["session_id"] in found:
            item["parent_rests"] = True


def _moves(request: StateRequest, mains: list[dict[str, Any]]) -> set[str]:
    """`release` of each main session the hub asks to release, and the main sessions whose prompts the hub holds back
    for a move (module docstring, `marks.held`)."""
    ids = [item["session_id"] for item in mains]
    releases = marks.listing(request.connection, ids)
    for item in mains:
        if item["session_id"] in releases:
            item["release"] = releases[item["session_id"]]
    return marks.held(request.connection, ids)


def _program(
    item: dict[str, Any],
    program: str | None,
    family: str | None,
    models: Sequence[str | None],
    kind: str | None = None,
) -> None:
    """`program` of a session of a further agent program (module docstring; `agents.programs`, rule E-76): the hub's
    model - `model_id_pref`, `model_required` and the model of `binding` follow it -, the family's allow-list for the
    access kind `kind` and the tool lists. `models`: the models named for the session (`access.PROGRAM_MODELS`,
    `programs.session_model`). The first report of a model access binds such a session as well (`transitions`), and a
    runner takes the model of a listed binding before every other field (`agent_runner.sessions.desired.parse`): the
    entry keeps the binding a runner of every version knows and names one model in all its fields."""
    if program is None or family is None or program not in programs.PROGRAM_TOOLS:
        return
    item["program"] = programs.state_entry(program, family, *models, kind=kind)
    item["model_id_pref"] = item["program"]["model_id"]
    item.pop("model_required", None)
    if item["model_id_pref"] is not None:
        item["model_required"] = True
    if "binding" in item:
        item["binding"]["model_id"] = item["model_id_pref"]


def _retired(item: dict[str, Any], row: tuple[Any, ...]) -> None:
    """A model the provider retired is named to no device: `model_id_pref`, `model_required` and the model of `binding`
    follow the access decision's rule (`access.running`), so the device starts and resumes the session on the model its
    order was made for."""
    known = settings.access()
    catalog = None if known is None else known.catalog
    model, required = access.running(catalog, (row[9], bool(row[19])), row[25], row[20])
    if model != row[9]:
        item["model_id_pref"] = model
        if not required:
            item.pop("model_required", None)
    if row[20] is not None and row[21] is not None:
        item["binding"]["model_id"] = access.running(catalog, (row[21], True), row[25], row[20])[0]


def _vm(row: tuple[Any, ...], *, pinned: bool) -> dict[str, Any]:
    """Which VM the session takes (module docstring): `vm_dedicated` or `vm_id_pref`; empty for any."""
    if row[18]:
        # a test workgroup (ADR-112): a fresh VM of the task's own, never a chosen one, outside the VM limit
        return {"vm_dedicated": True}
    if row[10] is not None and pinned:
        # only an operator's stored choice counts (rule E-78 point 6, `load.pinned_tasks`)
        return {"vm_id_pref": row[10]}
    return {} if row[28] is None else {"vm_id_pref": row[28]}  # the VM the hub named for the session (ADR-3028)


def _vm_order(row: tuple[Any, ...], *, pinned: bool) -> dict[str, Any] | None:
    """`vm`, the VM the device runs the session in and no other (module docstring, rule E-110): an operator's choice
    while the session has no VM yet - not in a test workgroup, where the task has a VM of its own -, else the one the
    hub named."""
    if pinned and row[10] is not None and row[31] is None and not row[18]:
        return vmnames.order(row[10], True, None)
    return vmnames.order(row[30], bool(row[32]), vmnames.sized(row[26], row[27], row[33]))


def _entry(request: StateRequest, row: tuple[Any, ...], mains: _Mains) -> dict[str, Any]:
    """The entry of one session of `sessions` (module docstring) from a row of `provide`'s query."""
    item: dict[str, Any] = {
        "session_id": str(row[0]),
        "task_id": str(row[1]),
        "org_id": str(row[2]),
        "wg_id": str(row[3]),
        "state": row[4],
        "parent_session_id": None if row[5] is None else str(row[5]),
        "depth": row[6],
        "owner_id": str(row[7]),
        "model_access_pref": row[8],
        "model_id_pref": row[9],
        "github_identity": None if row[11] is None else str(row[11]),
        "task_github_identity": None if row[12] is None else str(row[12]),
        "fallback": {"own_to_dfx": row[14], "operator_to_platform": row[15]},
        "model_consent": row[16],
        "vm_cpus": row[26],  # the workgroup's session VM in packages (13-work-vm.md section 2)
        "vm_class": row[27],  # the class of the device: the RAM and disk per core of a new VM
    }
    if row[19]:
        # the requested or the task's model (ADR-641 section 2, ADR-818 section 5), or the model of the owner's
        # setting for subagents (ADR-1032); a role model or an executor model the hub chose is a preference and not
        # required (ADR-1012 section 4, `access.REQUIRED_MODEL`)
        item["model_required"] = True
    if row[20] is not None:
        item["binding"] = {"family": row[20], "model_id": row[21]}  # ADR-791
    _retired(item, row)
    item.update(_vm(row, pinned=row[1] in mains.pinned))
    item["vm"] = _vm_order(row, pinned=row[1] in mains.pinned)
    if row[13]:
        item["task_closed"] = True
    if row[22]:
        item["logs_read"] = True  # production logs stay with the permitted provider families (ADR-775 section 3)
    # the program the task is pinned to (ADR-1027 owner decision 6), left out for a task without a pin
    item.update({} if row[23] is None else {"agent_program": row[23]})
    _program(item, row[23], row[24], row[25], row[29])
    if row[6] == 0:
        # a suspend keeps the orchestrator (ADR-320 section 4): the golden switch may pause it to move its VM; every
        # other main session has a lifetime and rests at it between turns instead of failing (task 01a29fc0)
        item.update({"orchestrator_kept": True} if item["session_id"] in mains.kept else {"rest_at_limit": True})
        gate = mains.kept.get(item["session_id"])
        if gate is not None:
            item["orchestrator_gate"] = gate  # no prompt before its tools are back in its VM (ADR-320 section 4)
        previous = mains.resumed.get(item["session_id"])
        if previous is not None:
            item["resume_from"] = previous
        checkpoint, refused = mains.offers[item["session_id"]]
        if checkpoint is not None:
            item["context"] = checkpoint
        elif refused is not None:
            item["context_refused"] = refused
        overflowed = mains.overflowed.get(item["task_id"], [])
        if overflowed:
            item["overflowed_sessions"] = overflowed  # whatever is offered or refused (ADR-064 section 1a)
    return item


SESSIONS_SQL = (
    "SELECT s.id, s.task_id, s.org_id, s.wg_id, s.state, s.parent_session_id, s.depth, s.owner_id,"
    " COALESCE(u.model_access, 'auto'),"
    f" COALESCE(s.requested_model, {SETTING_MODEL},"
    # neither the task's model nor the parent's for a subagent with a program of its own (`access.OWN_PROGRAM`)
    f" CASE WHEN NOT ({access.OWN_PROGRAM}) THEN COALESCE(t.model_id, {PARENT_MODEL}) END, u.model_id),"
    " (SELECT v.id FROM hub.vm v WHERE v.id = t.placement_vm_id AND v.device_id = s.device_id"
    " AND v.wg_id = s.wg_id AND v.state <> 'deleted' AND s.depth = 0), s.github_identity, t.github_identity,"
    " t.state = 'closed', COALESCE(u.fallback_own_to_dfx, false), COALESCE(u.fallback_operator_to_platform, true),"
    " t.model_consent, s.restore_object, COALESCE(p.vm_per_task, false),"
    f" {access.REQUIRED_MODEL},"
    f" CASE {BINDING_OF} END, CASE {BINDING_MODEL_OF} END,"
    " EXISTS (SELECT 1 FROM hub.log_query q WHERE q.task_id = s.task_id AND (q.outcome IS NULL OR q.outcome = %s)),"
    " COALESCE(sc.agent_program, (SELECT c.agent_program FROM hub.task_combination c WHERE c.task_id = s.task_id)),"
    " COALESCE(sc.provider_family,"
    " (SELECT c.provider_family FROM hub.task_combination c WHERE c.task_id = s.task_id)),"
    f" {access.PROGRAM_MODELS},"
    " (SELECT w.session_vm_cpus FROM hub.wg w WHERE w.id = s.wg_id),"
    f" (SELECT {vm_size.class_sql('dv')} FROM hub.device dv WHERE dv.id = s.device_id),"
    # the running VM the hub named with the placement, until the session's VM is known (ADR-3028)
    " (SELECT v.id FROM hub.vm v WHERE v.id = s.join_vm_id AND v.device_id = s.device_id AND v.wg_id = s.wg_id"
    " AND v.state = 'running' AND s.vm_id IS NULL),"
    # the access kind of the session's combination, whose models a session of a further program runs (`_program`)
    " COALESCE(sc.access_kind, (SELECT c.access_kind FROM hub.task_combination c WHERE c.task_id = s.task_id)),"
    # the VM the hub named (`_vm_order`), none that is deleted or another device's or workgroup's, the one the session is
    # on, whether the named one exists, and the RAM budget of the device, from which the size of a new one follows
    f" {vmnames.ordered_sql('COALESCE(s.named_vm_id, s.vm_id)')}, s.vm_id, EXISTS (SELECT 1 FROM hub.vm v"
    " WHERE v.id = COALESCE(s.named_vm_id, s.vm_id) AND v.state <> 'deleted'),"
    " (SELECT (dv.capacity->>'vm_memory_budget_mib')::bigint FROM hub.device dv WHERE dv.id = s.device_id)"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " LEFT JOIN hub.user_settings u ON u.user_id = s.owner_id"
    " LEFT JOIN hub.wg_vm_policy p ON p.wg_id = s.wg_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " LEFT JOIN hub.session f ON f.id = s.failover_of"
    " LEFT JOIN hub.session ps ON ps.id = s.parent_session_id AND ps.device_id IS DISTINCT FROM s.device_id"
    f" AND (t.model_id IS NULL OR t.model_by_role) AND s.requested_model IS NULL AND {SETTING_MODEL} IS NULL"
    f" AND NOT ({access.OWN_PROGRAM})"
    " LEFT JOIN hub.session pf ON pf.id = ps.failover_of"
    " WHERE s.id = ANY(%s::uuid[]) AND s.device_id = %s AND s.state NOT IN ('stopped', 'failed')"
    " ORDER BY s.created_at, s.id"
)
"""The rows of the device's sessions (`provide`), by the IDs of `StateRequest.live_sessions` (ADR-1191, V1).

Read in one statement over the device's sessions, the planner judged the device's live sessions by its whole history (a
device that ran 300,000 sessions with one running: about 4,000 rows estimated), and this statement's per-row subqueries
made that estimate cost enough for a parallel plan and its compilation (JIT), which took 90 to 150 ms for one row. By
the IDs it knows how many rows it reads. Both reads run in the request's one repeatable-read snapshot
(`agent_hub.device.routes`), and the second keeps every condition of the first, so the rows are the same."""


def of_sessions(request: StateRequest) -> tuple[kept.Read, ...]:
    """The read of the rows of the device's sessions; none without a session."""
    live = [session for session, _wg in request.live_sessions()]
    return (kept.Read(SESSIONS_SQL, (LOGS_READ_OUTCOME, live, request.device_id)),) if live else ()


def _pull_repos(request: StateRequest, mains: list[dict[str, Any]]) -> None:
    """`pull_repos` of every main session whose task has an open pull request (module docstring): one statement over
    the open pull requests of the sessions' organizations, whatever the number of sessions (`pull_repos.of_tasks`)."""
    found = pull_repos.of_tasks(request.connection, {item["org_id"] for item in mains})
    for item in mains:
        repos = found.get(item["task_id"])
        if repos:
            item["pull_repos"] = repos  # the guest of a new VM knows the task's open pull requests


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The five fields for the device of `request` (module docstring)."""
    rows = [row for read in of_sessions(request) for row in kept.rows(request.connection, read)]
    listed = [row for row in rows if request.view.reads_wg(row[3])]
    read = _together(request, listed)
    mains_read = _mains(request, listed, read.offers)
    sessions = [_entry(request, row, mains_read) for row in listed]
    below = request.runner_below()
    _name_placed(read.placed, sessions, below)
    if sessions:  # without a session every read of these is of an empty list (ADR-1191, V1)
        _interrupts(request, sessions)
        _orders(request, sessions)
    # ADR-820 (WP-00): the fields later work packages register per session (`<area>/session_decisions.py:FIELDS`)
    decisions.session_fields(request, sessions)
    mains = [item for item in sessions if item["depth"] == 0]
    held = _moves(request, mains) if mains else set()
    # only the main sessions and prompts of each task from its newest start of the routing on (ADR-1191, KONZEPT E-87)
    routed = read.routed
    _resting(request, sessions, routed)
    pending: list[dict[str, Any]] = []
    delivered: dict[str, list[str]] = {}
    for item in mains:
        found = routed[item["session_id"]]
        delivered[item["session_id"]] = [p.event_id for p in found.delivered[-prompts.DELIVERED_KEEP :]]
        if item["state"] == STOPPING or item["session_id"] in held or runner_version.withheld(below, item["state"]):
            continue
        pending.extend(
            {
                "task_id": item["task_id"],
                "session_id": item["session_id"],
                "scope_id": p.scope_id,
                "scope_seq": p.scope_seq,
                "event_id": p.event_id,
            }
            for p in found.pending
        )
    _pull_repos(request, mains)
    ids = [item["event_id"] for item in pending]
    # without a pending prompt neither read can find one (ADR-1191, V1: two statements on an empty list per request)
    if ids:
        kept.foresee(request.connection, (), [prompts.via_agent_read(ids), prompts.withdrawing_read(ids)])
    agent: set[str] = prompts.via_agent(request.connection, ids) if ids else set()
    withdrawn: set[str] = prompts.withdrawing(request.connection, ids) if ids else set()
    # the requesting device's row exists: the signature gate admitted it; its class (`vm_size.class_sql`, the stored
    # `vm_class`) and capacity from the row the device state keeps (`agent_hub.device.row`)
    device = cast(device_row.DeviceRow, request.device())
    # ADR-1872: the hub's order of the device's running session VMs for new sessions, in one statement, only while the
    # device has a session of the hub (no session, no placement)
    order = density.section(request.connection, request.device_id, request.now) if sessions else {}
    # ADR-1882 amendments of 2026-12-23: the tasks of the device whose Review 2 fell back to the base's model, and those
    # that cannot start the preferred model at all - one statement for both, only while the device has a session
    fell_back, task_models = (
        review2.fallbacks_and_task_models(request.connection, [row[1] for row in listed]) if listed else ({}, {})
    )
    return {
        "vm_class": device.vm_class,
        # rule E-84 point 2 (owner decision of 2026-12-15): the size of a VM request that names none
        "default_cpus": vm_size.default_cpus(device.vm_class),
        density.FIELD: order,
        # ADR-1594: the tests the runner sends to a test VM of `test.run` (null while `tests_in_run_vm` is off)
        "test_rule": test_rule.rule(request.config.features),
        # ADR-2194: what only a person can do, the reasons of a question (null while `work_through` is off)
        question_rule.FIELD: question_rule.rule(request.config.features),
        # ADR-1824: whether the device keeps warm reserve VMs (the switch `warm_vm_pool`; false: VMs only on demand)
        "warm_pool": request.config.features.enabled(WARM_VM_POOL),
        # ADR-1836: the cores of an ordinary work VM (null while `work_vm_one_core` is off)
        "work_max_cpus": work_cap.work_max_cpus(request.config.features),
        "work_cap_scopes": work_cap.work_cap_scopes(request.config.features),
        "report_vm_purpose": work_cap.REPORT_VM_PURPOSE,
        "report_vm_assignment": work_cap.REPORT_VM_ASSIGNMENT,
        "report_job_disk": work_cap.REPORT_JOB_DISK,
        "work_start_scope": work_cap.WORK_START_SCOPE,
        # ADR-1849: the hard lifetime of a test or CI VM (null while `run_vm_lifetime` is off)
        "run_vm_lifetime": run_lifetime.policy(request.config.features),
        # ADR-2488: the result files of a test run (null while `test_run_files` is off)
        "test_run_files": run_files.policy(request.config.features),
        # ADR-1882: the hub's Review 2 model of every base with a preferred one, for the device's gates
        review2.FIELD: review2.models(),
        review2.FALLBACKS: fell_back,
        review2.TASK_MODELS: task_models,
        "sessions": sessions,
        "pending_prompts": pending,
        "delivered_prompt_event_ids": delivered,
        "prompt_queue": {
            "via_agent": [event for event in ids if event in agent],
            "withdrawn": [event for event in ids if event in withdrawn],
        },
        start_failures.RESTORE_REPORTS: True,
        TRANSITION_RESETS: True,
        STARTS_AHEAD: True,
        START_STEPS_AHEAD: True,
    }


SECTION = Section(
    fields=(
        "vm_class",
        "default_cpus",
        density.FIELD,
        "test_rule",
        question_rule.FIELD,
        "warm_pool",
        "work_max_cpus",
        "work_cap_scopes",
        "report_vm_purpose",
        "report_vm_assignment",
        "report_job_disk",
        "work_start_scope",
        "run_vm_lifetime",
        "test_run_files",
        review2.FIELD,
        review2.FALLBACKS,
        review2.TASK_MODELS,
        "sessions",
        "pending_prompts",
        "delivered_prompt_event_ids",
        "prompt_queue",
        start_failures.RESTORE_REPORTS,
        TRANSITION_RESETS,
        STARTS_AHEAD,
        START_STEPS_AHEAD,
    ),
    provide=provide,
    of_sessions=of_sessions,
)
