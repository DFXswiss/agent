"""Whether a session compacts its conversation earlier than its model's window, and at how many tokens (ADR-5798).

`decide` is the one rule. Every way a session starts takes its answer: the device state names the tokens of each session
placed on a device (`agent_hub.sessions.device_state`, read for a first start, a resume, a replacement or recovery
attempt, a child on another device and the hosted orchestrator alike), and the registration answer names them for a
child its parent's device starts before a device state lists it (`agent_hub.operations.register`). The task row shows
the same answer for the task's main session (`shown`). No device decides anything: runner and guest carry the number
over.

- A main session that is an orchestrator never compacts early, whatever was chosen: the hosted orchestrator
  (`HOSTED`), the main session of a task with the handling `orchestrator` (`HANDLING`) and that of a task in the
  working mode `coordinator` (`MODE`). Its subagents are ordinary sessions.
- Any other main session follows the choice stored with its task.
- A subagent follows its own order where its request named one, else the choice stored with its task.
- A model whose window is not larger than the threshold gets nothing (`WINDOW`): the program compacts at that window
  by itself.

Off means that nothing is sent: the program compacts when the window of its model is full.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_hub.agents import programs
from agent_hub.errors import HubError
from agent_hub.handling.settings import ORCHESTRATOR
from agent_hub.profiles.model import ORCHESTRATOR as HOSTED_PROFILE

EARLY_COMPACTION_TOKENS = 200_000
"""The threshold: the tokens of context at which a session that compacts early does so. This is its only place; a change
of the value is a change of this line. The reason and the measured figures are in
`docs/platform/adr/5798-sessions-compact-their-context-earlier.md`, section "The threshold"."""

COORDINATOR = "coordinator"
"""The working mode of `agent_hub.modes.store`, named here as that module imports the task rows, which read this one."""
FIELD = "early_compaction"
"""The choice in `POST /v1/tasks`, and the column of `hub.task` and `hub.session` that keeps it."""
STATE_FIELD = "compact_tokens"
"""The tokens in an entry of `sessions` of the device state; left out for a session that does not compact early."""
TAKES = "child_compaction"
"""The field of the device state that says this hub takes `child_compaction` in the registration of a
`subagent.request`: a runner names it only to such a hub."""
ANSWER = "child_compact_tokens"
"""The tokens of a child in the registration answer, only for a registration that named `child_compaction`."""
FOLLOW, ON, OFF = "task", "on", "off"
"""The values of `child_compaction`: the order of the subagent named nothing, early compaction, or none."""

HOSTED, HANDLING, MODE, CHOICE, WINDOW = "hosted", "handling", "mode", "choice", "window"
"""Why a session does not compact early: the three kinds of orchestrator, the choice, and the window of its model."""


@dataclass(frozen=True)
class Facts:
    """What `decide` needs of a session and its task."""

    main: bool
    hosted: bool
    handling: str
    coordinator: bool
    chosen: bool
    """The choice stored with the task."""
    ordered: bool | None = None
    """What the order of a subagent named; None: nothing."""


@dataclass(frozen=True)
class Decision:
    tokens: int | None
    """At how many tokens the session compacts; None: when the window of its model is full."""
    reason: str | None
    """Why it does not compact early (`HOSTED` and the others), None while it does."""


def orchestrating(facts: Facts) -> str | None:
    """Which kind of orchestrator the main session of the task is, None for an ordinary one."""
    if facts.hosted:
        return HOSTED
    if facts.handling == ORCHESTRATOR:
        return HANDLING
    return MODE if facts.coordinator else None


def decide(facts: Facts, window: int | None = None) -> Decision:
    """The one rule (module docstring). `window`: the context window of the session's model, None when the hub knows
    none for it - the program then takes the smaller of its model's window and the tokens by itself."""
    kind = orchestrating(facts) if facts.main else None
    if kind is not None:
        return Decision(None, kind)
    chosen = facts.chosen if facts.main or facts.ordered is None else facts.ordered
    if not chosen:
        return Decision(None, CHOICE)
    if window is not None and window <= EARLY_COMPACTION_TOKENS:
        return Decision(None, WINDOW)
    return Decision(EARLY_COMPACTION_TOKENS, None)


def ordered(named: str | None) -> bool | None:
    """What `child_compaction` of a registration says: the order's own choice, None to follow the task."""
    return None if named in (None, FOLLOW) else named == ON


MODE_ON = (
    "EXISTS (SELECT 1 FROM hub.task_mode cm WHERE cm.task_id = t.id"
    f" AND cm.mode = '{COORDINATOR}' AND cm.state = 'on')"
)
FACTS = (
    "jsonb_build_array(s.depth = 0,"
    f" COALESCE(t.agent_profile->>'name' = '{HOSTED_PROFILE}', false), t.handling, {MODE_ON},"
    " t.early_compaction, s.early_compaction)"
)
"""SQL over a session `s` and its task `t`: the values of `Facts` in their order, one column of a row that is read
anyway."""


def of_row(value: list[Any], window: int | None) -> Decision:
    """`decide` for the column `FACTS`."""
    return decide(Facts(*value), window)


def window_of(catalog: Any, model: str | None) -> int | None:
    """The context window of `model`: the one of the hub's model catalog (`agent_hub.config.ModelCatalog`, None without
    one), else of a further program's family; None for a model neither names and for no model."""
    if model is None:
        return None
    entry = None if catalog is None else catalog.models().get(model)
    if entry is not None:
        return int(entry["context_window"])
    found = (item.context_window for items in programs.FAMILY_MODELS.values() for item in items)
    named = (item.model_id for items in programs.FAMILY_MODELS.values() for item in items)
    return dict(zip(named, found, strict=True)).get(model)


def shown(task: Mapping[str, Any], chosen: bool, window: int | None) -> dict[str, Any]:
    """`compaction` of a task row: the stored choice (`chosen`), and for the task's main session whether it compacts
    early (`early`), at how many tokens (`tokens`) and why not (`reason`). `task`: the row, whose handling, working
    modes and profile are read already."""
    profile = task.get("agent_profile")
    facts = Facts(
        main=True,
        hosted=isinstance(profile, Mapping) and profile.get("name") == HOSTED_PROFILE,
        handling=str(task["handling"]),
        coordinator=any(mode["mode"] == COORDINATOR for mode in task.get("modes") or ()),
        chosen=chosen,
    )
    found = decide(facts, window)
    return {"chosen": chosen, "early": found.tokens is not None, "tokens": found.tokens, "reason": found.reason}


def check_new_task(named: bool | None, *, hosted: bool, handling: str, modes: list[str] | tuple[str, ...]) -> bool:
    """The choice a new task is stored with: the one the request named, on without one. Switching it on by name for a
    task that opens with an orchestrator is refused (`403 forbidden` with the reason `orchestrator`, as a fixed
    handling is, `agent_hub.handling.task`); switching it off is stored, for its subagents follow it."""
    facts = Facts(main=True, hosted=hosted, handling=handling, coordinator=COORDINATOR in modes, chosen=True)
    if named and orchestrating(facts) is not None:
        raise HubError("forbidden", detail={"reason": "orchestrator"})
    return named is not False
