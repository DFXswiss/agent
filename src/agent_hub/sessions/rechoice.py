"""The hub chooses the agent program of a task again that found no model access (ADR-1027 section 5, amendment of
2026-12-29).

A task that names no combination gets the program the hub chooses among the accesses of both programs
(`agent_hub.agents.choice`). While nobody has an access nothing is there to choose from, and the task gets the first
program. A login of either program continues it all the same (`agent_hub.sessions.model_kinds.CHOSEN_AGAIN`), and
`choose_again` makes the choice anew before the next main session of the task is created: by the hub after a login
(`agent_hub.sessions.retry.start`), by the platform's own attempt (`agent_hub.sessions.recovery.start`), and by every
other start after such a failure through `after_failure`: a person's follow-up (`agent_hub.tasks.service.add_prompt`),
the watch and auto-fix (`agent_hub.contexts.watch._start`), the guard of open pull requests and the coordinator's wake
(`agent_hub.openpulls.store.start_main`), a monitor's run (`agent_hub.monitorops.placement.place`), the notices of a
hosted orchestrator (`agent_hub.monitorops.orchestrator.place`) and the next session of one a move released
(`agent_hub.sessions.prompts.carry_over`).

- It is the choice of a new task of the owner at that moment: the same rules, among the accesses there are now. A record
  its owner logged out of is none, as at the creation (`agent_hub.credentials.records.LOGGED_IN`); it keeps the task
  from paid access all the same, an own one without the owner's crossing (`choice.Facts.ended`), one of an organization
  always (`choice.Access.login`), so a later login continues it.
- It holds only for a task whose program the hub chose (`by_hub`), that never worked and that has a main session which
  failed for want of an access. The trigger `task_combination_fixed` refuses every other change of a combination. What a
  person, an admin or a named model decided stays, and so does the program of a task with a conversation.
- It asks nothing about which access the hub had chosen the program for: an own subscription of the first program alone
  leaves no key (`hub.task_combination.access_key`), one of the second does, so a rule by the key would treat them
  differently.
- The role model the hub stored for the program (`hub.task.model_by_role`, ADR-1012 section 4) is chosen again with it;
  a task with a model a person chose keeps both.
- An owner who prefers DFX access is left with the combination there is: no login of theirs serves the task then.
- A hosted orchestrator (ADR-320) is chosen again by its own rule (`agent_hub.agents.hosted_choice`): the subscriptions
  of its owner's organizations, whatever its owner prefers, and the owner's own accesses only while none of those has
  one. The hub gives it no combination for the first program (`agent_hub.agents.pinning`), so one without a combination
  is open as well; it gets one once the second program wins or an organization's logged-out subscription of that one
  has to keep it from paid access (`Combination.gated`), and one that has a combination keeps having one.
- No choice here takes the access lock (`access.ACCESS_LOCK`, so `choice.Asked.starts` stays false). Every caller holds
  the lock of the task and with it the global audit lock (`agent_hub.sessions.taskstate`), which a creation holds while
  it chooses, so the choices here and those of new tasks come one after the other and count each other. A caller that
  places the session takes the placement lock after this choice, and that lock comes before the access lock
  (`agent_hub.scheduler.occupancy`, "Lock order").
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import choice, combinations, hosted_choice, pinning, session_types
from agent_hub.agents.combinations import Combination
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, TASK_HANDLING
from agent_hub.handling import settings as handling_settings
from agent_hub.models import access
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.scheduler import health, settings
from agent_hub.sessions import compaction_kept, model_kinds
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
OPEN_SQL = (
    "SELECT h.handling, h.model_id, h.analysis IS NOT NULL, COALESCE(h.agent_profile->>'name', '') = %s,"
    " (SELECT u.model_access FROM hub.user_settings u WHERE u.user_id = h.owner_id),"
    " c.agent_program, c.provider_family, c.access_kind, c.access_key"
    + model_kinds.CHOICE_JOIN
    + " WHERE h.id = %s AND "
    + model_kinds.CHOSEN_AGAIN
    + " AND EXISTS (SELECT 1 FROM hub.session f WHERE f.task_id = h.id AND f.depth = 0 AND f.state = 'failed'"
    " AND f.state_reason = ANY(%s))"
)
"""The task when the hub chooses its program again (module docstring), else no row: its handling and model, whether it
is an analysis and whether a hosted orchestrator (both get no role model), its owner's access preference and its
combination, null for a hosted orchestrator without one."""
NEWEST_SQL = (
    "SELECT id, state, state_reason FROM hub.session WHERE task_id = %s AND depth = 0"
    " ORDER BY created_at DESC, id DESC LIMIT 1"
)
"""The newest main session of the task with its state and the reason of it (`after_failure`)."""
STORE_SQL = (
    "UPDATE hub.task_combination SET agent_program = %s, provider_family = %s, access_kind = %s, access_key = %s"
    " WHERE task_id = %s"
)


def after_failure(connection: Connection, task: TaskRow, now: datetime, *, any_device: bool = False) -> bool:
    """`choose_again` for a start that did not follow a login or the failure itself: only while the newest main session
    of the locked task failed for want of an access. When only its device kept it from its access
    (`health.device_access`) the program stays, as for the platform's own attempt: another device is tried for it first;
    `any_device` (a person's follow-up) chooses then as well. Whether the program changed: a placement decided before is
    void then."""
    row = connection.execute(NEWEST_SQL, (task.id,)).fetchone()
    if row is None or row[1] != "failed" or row[2] not in model_kinds.REASONS:
        return False
    if not any_device and health.device_access(connection, row[0]):
        return False
    return choose_again(connection, task, now)


def choose_again(connection: Connection, task: TaskRow, now: datetime) -> bool:
    """Choose the combination and the role model of the locked task again when they are open (module docstring), before
    the next main session is created and placed; a task for which the hub chooses the same writes nothing. Whether the
    combination changed."""
    known = settings.access()
    if known is None or not known.features.enabled(MULTI_AGENT):
        return False
    row = connection.execute(OPEN_SQL, (ORCHESTRATOR, task.id, list(model_kinds.REASONS))).fetchone()
    if row is None:
        return False
    handling, model, analysis, hosted, preference, *held = row
    if not hosted and not model_kinds.of_both(preference):
        return False
    special = analysis or hosted
    window = session_types.types(connection, [task.id]).get(str(task.id)) == session_types.WINDOW
    asked = _asked(task, known, now, window=window, handling=None if special else handling)
    if hosted:
        found = hosted_choice.combination(connection, asked)
        if found.kind == combinations.PLATFORM:
            # DFX access, which only the first program runs: it stays as it is, as for an owner who prefers it
            return False
    else:
        found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    chosen = (found.program, found.family, found.kind, found.access)
    # a hosted orchestrator of the first program needs no combination unless one keeps it from paid access (`pinning`)
    changed = (found.further or found.gated) if held[0] is None else chosen != tuple(held)
    if held[0] is None:
        if changed:
            pinning.store(connection, task.id, found, now)
    elif changed:
        connection.execute(STORE_SQL, (*chosen, task.id))
    role = None if special else _role_model(connection, task, handling, found, known)
    if role != model:
        connection.execute(
            "UPDATE hub.task SET model_id = %s, model_by_role = %s WHERE id = %s", (role, role is not None, task.id)
        )
    if changed or role != model:
        compaction_kept.keep(connection, [task.id])  # the program or the model is another one (ADR-5798)
    return changed


def _asked(
    task: TaskRow, known: settings.AccessSettings, now: datetime, *, window: bool, handling: str | None = None
) -> choice.Asked:
    """For whom the hub chooses the program of the task again."""
    return choice.Asked(
        task.owner_id,
        task.org_id,
        task.wg_id,
        known.root_key,
        now,
        admin_on=known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        window=window,
        handling=handling,
    )


Failed = tuple[TaskRow, Mapping[str, Any], frozenset[str]]
"""The task of a failed session, the session's facts (`model_kinds.FACTS`) and the own kinds that serve it
(`model_kinds.own_kinds`)."""


def takes(connection: Connection, failed: Mapping[UUID, Failed], now: datetime) -> dict[UUID, frozenset[str]]:
    """Of the own kinds that serve each session of `failed` those its next attempt takes: no own API key for an
    ordinary task whose program is chosen again while the choice leaves the key out beside an own subscription its
    owner logged out of (`choice.bars_api_key`); a hosted orchestrator takes it. It reads one statement per owner of
    such a task, and only beside such a subscription a few more, once for all tasks the choice asks the same for."""
    found = {session: kinds for session, (_task, _facts, kinds) in failed.items()}
    api_keys, kept = frozenset(choice.API_KEYS.values()), dict[Any, Any]()
    beside = {
        session: task
        for session, (task, facts, kinds) in failed.items()
        if not kinds.isdisjoint(api_keys)
        and model_kinds._open(facts)
        and not facts["hosted"]
        and facts["preference"] in (None, "auto")
        and access.logged_out(connection, task.owner_id, kept)
    }
    known = settings.access()
    if known is None or not beside:
        return found
    types = session_types.types(connection, [task.id for task in beside.values()])
    barred: dict[tuple[UUID, UUID, UUID, bool], bool] = {}
    for session, task in beside.items():
        asked = _asked(task, known, now, window=types.get(str(task.id)) == session_types.WINDOW)
        same = (asked.user, asked.org, asked.wg, asked.window)
        if same not in barred:
            barred[same] = choice.bars_api_key(connection, asked)
        if barred[same]:
            found[session] -= api_keys
    return found


def _role_model(
    connection: Connection, task: TaskRow, handling: str, pinned: Combination, known: settings.AccessSettings
) -> str | None:
    """The role model of the task's handling where `pinned` allows it, as a new task gets it
    (`agent_hub.handling.task.start_model`)."""
    if not known.features.enabled(TASK_HANDLING):
        return None
    return handling_settings.fits(
        known.catalog, pinned, handling_settings.role_model(connection, task.org_id, handling)
    )
