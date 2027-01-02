"""Whether a session compacts its conversation earlier than its agent program does, and at how many tokens (ADR-5798).

`decide` is the one rule. Every way a session starts takes its answer: the device state names the tokens of each session
placed on a device (`agent_hub.sessions.device_state`, read for a first start, a resume, a replacement or recovery
attempt, a child on another device and the hosted orchestrator alike), and the registration answer names them for a
child its parent's device starts before a device state lists it (`agent_hub.operations.register`). What applies to the
main session of a task is stored with the task by the same rule whenever an input changes
(`agent_hub.sessions.compaction_kept`), and the task row shows what is stored. No device decides anything: runner and
guest carry the number over.

- A main session that is an orchestrator never compacts early, whatever was chosen: the hosted orchestrator
  (`HOSTED`), the main session of a task with the handling `orchestrator` (`HANDLING`) and that of a task in the
  working mode `coordinator` (`MODE`). Its subagents are ordinary sessions.
- Any other main session follows the choice stored with its task.
- A subagent follows its own order where its request named one, else the choice stored with its task.
- The third agent program has no setting at its pinned version that the platform's way of running it obeys, so its
  sessions get nothing and the choice has no effect for them (`PROGRAM`, `SETTINGS`).
- A model whose window is not larger than the threshold gets nothing (`WINDOW`): the program compacts below that window
  by itself.

Off means that nothing is sent: the program does what it does by itself, which is not the same for each program and
model (ADR-5798, "What off means").
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_hub.agents import programs
from agent_hub.errors import HubError
from agent_hub.handling.settings import ORCHESTRATOR
from agent_hub.profiles.model import ORCHESTRATOR as HOSTED_PROFILE

EARLY_COMPACTION_WINDOW = 250_000
"""The threshold: the context window the first agent program reckons with in a session that compacts early. This is its
only place; a change of the value is a change of this line. The reason and the measured figures are in
`docs/platform/adr/5798-sessions-compact-their-context-earlier.md`, section "The threshold"."""
COMPACTION_RESERVE = 33_000
"""How far below its window the first agent program starts to compact, measured with its pinned version 2.1.355 on
2027-01-02 (ADR-5798, same section); to be measured again when the version changes."""
EARLY_COMPACTION_TOKENS = EARLY_COMPACTION_WINDOW - COMPACTION_RESERVE
"""At how many tokens of context a session that compacts early does so, with either program."""
SETTINGS: dict[str, int | None] = {
    programs.CODEX_APP_SERVER: EARLY_COMPACTION_TOKENS,
    programs.ANTIGRAVITY_CLI: None,
}
"""The number each further agent program is given: the second one compacts exactly at its limit and takes no reserve off
it; the third one has no setting that works (module docstring). Every other session runs the first program, which is
given the window."""

COORDINATOR = "coordinator"
"""The working mode of `agent_hub.modes.store`, named here as that module stores the decision of this one."""
FIELD = "early_compaction"
"""The choice in `POST /v1/tasks`, and the column of `hub.task` and `hub.session` that keeps it."""
STATE_FIELD = "compact_tokens"
"""The number of `SETTINGS` in an entry of `sessions` of the device state; left out for a session that does not compact
early."""
TAKES = "child_compaction"
"""The field of the device state that says this hub takes `child_compaction` in the registration of a
`subagent.request`: a runner names it only to such a hub."""
ANSWER = "child_compact_tokens"
"""The same number of a child in the registration answer, only for a registration that named `child_compaction`."""
FOLLOW, ON, OFF = "task", "on", "off"
"""The values of `child_compaction`: the order of the subagent named nothing, early compaction, or none."""

HOSTED, HANDLING, MODE, PROGRAM = "hosted", "handling", "mode", "program"
CHOICE, WINDOW = "choice", "window"
"""Why a session does not compact early: the three kinds of orchestrator, its agent program, the choice, and the window
of its model."""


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
    """At how many tokens the session compacts; None: where its program does by itself."""
    reason: str | None
    """Why it does not compact early (`HOSTED` and the others), None while it does."""
    setting: int | None = None
    """What its agent program is given for it (`SETTINGS`), None for nothing."""


def orchestrating(facts: Facts) -> str | None:
    """Which kind of orchestrator the main session of the task is, None for an ordinary one."""
    if facts.hosted:
        return HOSTED
    if facts.handling == ORCHESTRATOR:
        return HANDLING
    return MODE if facts.coordinator else None


def setting_of(program: str | None) -> int | None:
    """What `program` is given to compact early, None for one that has no setting for it; None and every program that is
    not among `SETTINGS` is the first one."""
    return EARLY_COMPACTION_WINDOW if program is None else SETTINGS.get(program, EARLY_COMPACTION_WINDOW)


def decide(facts: Facts, window: int | None = None, program: str | None = None) -> Decision:
    """The one rule (module docstring). `window`: the context window of the session's model, None when the hub knows
    none for it - the first program then caps its setting at its model's window by itself. `program`: the agent program
    the session runs, None for the first one."""
    kind = orchestrating(facts) if facts.main else None
    if kind is not None:
        return Decision(None, kind)
    setting = setting_of(program)
    if setting is None:
        return Decision(None, PROGRAM)
    chosen = facts.chosen if facts.main or facts.ordered is None else facts.ordered
    if not chosen:
        return Decision(None, CHOICE)
    if window is not None and window <= EARLY_COMPACTION_WINDOW:
        return Decision(None, WINDOW)
    return Decision(EARLY_COMPACTION_TOKENS, None, setting)


def ordered(named: str | None) -> bool | None:
    """What `child_compaction` of a registration says: the order's own choice, None to follow the task."""
    return None if named in (None, FOLLOW) else named == ON


MODE_ON = (
    f"EXISTS (SELECT 1 FROM hub.task_mode cm WHERE cm.task_id = t.id AND cm.mode = '{COORDINATOR}' AND cm.state = 'on')"
)
_OF_TASK = f"COALESCE(t.agent_profile->>'name' = '{HOSTED_PROFILE}', false), t.handling, {MODE_ON}, t.early_compaction"
FACTS = f"jsonb_build_array(s.depth = 0, {_OF_TASK}, s.early_compaction)"
"""SQL over a session `s` and its task `t`: the values of `Facts` in their order, one column of a row that is read
anyway."""
MAIN_FACTS = f"jsonb_build_array(true, {_OF_TASK})"
"""The same over a task `t` for its main session, also before it has one."""


def of_row(value: list[Any], window: int | None, program: str | None) -> Decision:
    """`decide` for the column `FACTS` or `MAIN_FACTS`."""
    return decide(Facts(*value), window, program)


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


def stored(value: list[Any], window: int | None, program: str | None) -> dict[str, Any]:
    """`hub.task.compaction` for the column `MAIN_FACTS`, as the task row shows it: the choice of the task (`chosen`),
    and for its main session whether it compacts early (`early`), at how many tokens (`tokens`) and why not
    (`reason`)."""
    facts = Facts(*value)
    found = decide(facts, window, program)
    return {"chosen": facts.chosen, "early": found.tokens is not None, "tokens": found.tokens, "reason": found.reason}


def check_new_task(named: bool | None, *, hosted: bool, handling: str, modes: list[str] | tuple[str, ...]) -> bool:
    """The choice a new task is stored with: the one the request named, on without one. Switching it on by name for a
    task that opens with an orchestrator is refused (`403 forbidden` with the reason `orchestrator`, as a fixed
    handling is, `agent_hub.handling.task`); switching it off is stored, for its subagents follow it."""
    facts = Facts(main=True, hosted=hosted, handling=handling, coordinator=COORDINATOR in modes, chosen=True)
    if named and orchestrating(facts) is not None:
        raise HubError("forbidden", detail={"reason": "orchestrator"})
    return named is not False
