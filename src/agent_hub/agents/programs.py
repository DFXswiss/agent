"""What the hub decides for a session of the second and the third agent program (ADR-1027 sections 6, 7 and 9; rule
E-76: a device decides nothing the hub can decide).

Two tables, the only place of these facts:

- `FAMILY_MODELS` - per relayed provider family (`openai`, `google`) the models a task may name and their context
  windows: the family's allow-list. A task's model (`combinations.model_allowed`, the pin's and the `subagent.request`'s
  check) is one of them or none. The gateway of the session's guest admits only a model of the list
  (`agent_guest.relay_gateway.through_relay`). A task without a model runs the family's named default
  (`FAMILY_DEFAULTS`, ADR-1027 amendment of 2026-12-13): the session always names a listed model, because a program's
  own default need not be on the list (the second program's pinned version defaults to a model the list does not
  hold). A family without a named default (`google`) leaves the choice to its program, whose own default is on the
  list (ADR-1027 section 12 e).
- `PROGRAM_TOOLS` - per agent program the tool kinds a session may be allowed (`permitted_kinds`: the guest answers a
  permission request of another kind with the program's reject option) and the program's built-in tools switched off
  for the session (`disabled_tools`). The second program asks only for file changes (its approval policy is
  `untrusted` and its own sandbox off, `danger-full-access`, both fixed by the guest; ADR-1027 amendment of
  2026-12-13): the guest decides each of them by the session's path check, so both lists stay empty. The guest keeps
  only the check of each location of a request against its policy (like GU-04 for the first program) and refuses a
  start without these lists (`decision_missing`).

`state_entry` is the `program` of a session in `GET /v1/device/state` (`agent_hub.sessions.device_state`): the model
the session runs (`model_id`, `session_model`: null only for a family without a named default), the family's
allow-list and the two tool lists. The runner
carries the model and the list into the relay form of the session's provisioning and the tool lists into the guest's
start, choosing nothing itself (`agent_runner.sessions.desired.Program`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

OPENAI, GOOGLE = "openai", "google"
CODEX_APP_SERVER, ANTIGRAVITY_CLI = "codex-app-server", "antigravity-cli"
"""The relayed families and the further programs (the names of `agent_hub.agents.combinations`, which imports this
module for `model_allowed`)."""


@dataclass(frozen=True)
class FamilyModel:
    model_id: str
    context_window: int


FAMILY_MODELS: dict[str, tuple[FamilyModel, ...]] = {
    OPENAI: (FamilyModel("gpt-5.2-codex", 400_000), FamilyModel("gpt-6.3-astra", 1_050_000)),
    GOOGLE: (
        FamilyModel("gemini-4-neon-low", 524_288),
        FamilyModel("gemini-4-neon-medium", 524_288),
        FamilyModel("gemini-4-neon-high", 524_288),
        FamilyModel("gemini-4-neon-xhigh", 524_288),
    ),
}
"""The models of each relayed family (module docstring). `gemini-4-neon-medium` is the third program's own default
(ADR-1027 section 12 e); the context window of the family is up to 512K (ADR-1027, "Sources"). `gpt-6.3-astra` is the
preferred Review 2 model of `develop` (ADR-1882), with the context window its provider documents (1,050,000 tokens);
listing it lets a session of the family name it, it grants no access and changes no default (`FAMILY_DEFAULTS`). The
list prices of the family `openai` stand in the model catalog (`contracts/model-catalog.example.json`), which offers
none of these models."""

FAMILY_DEFAULTS: dict[str, str | None] = {OPENAI: "gpt-5.2-codex", GOOGLE: None}
"""The model a session of a family runs when its task names none (module docstring): one of `FAMILY_MODELS`, or None
where the program's own default is on the family's list."""


@dataclass(frozen=True)
class Tools:
    permitted_kinds: tuple[str, ...]
    disabled_tools: tuple[str, ...]


PROGRAM_TOOLS: dict[str, Tools] = {
    CODEX_APP_SERVER: Tools((), ()),
    ANTIGRAVITY_CLI: Tools(
        ("read", "search", "think", "edit"),
        (
            "run_command",
            "manage_task",
            "invoke_subagent",
            "run_workflow",
            "schedule",
            "search_web",
            "read_url_content",
            "generate_image",
            "ask_question",
        ),
    ),
}
"""The tool lists of each further agent program (module docstring): the third program may read, search, think and
edit - the first program's tool list -, and its built-in command execution, subagents, workflows, schedules, web
access, image generation and questions are switched off for the session (`_meta.agy.disabledTools`)."""


def allows(family: str, model: str) -> bool:
    """`model` is one of the relayed family's models (`FAMILY_MODELS`)."""
    return any(item.model_id == model for item in FAMILY_MODELS.get(family, ()))


def offered(model: str) -> bool:
    """`model` is a model of some relayed family (`agent_hub.models.allowed.check_task`)."""
    return any(allows(family, model) for family in FAMILY_MODELS)


def state_tools(program: str) -> dict[str, list[str]]:
    """The tool lists of a further program as the guest's start takes them (`tools`, module docstring)."""
    tools = PROGRAM_TOOLS[program]
    return {"permitted_kinds": list(tools.permitted_kinds), "disabled_tools": list(tools.disabled_tools)}


def session_model(family: str, *models: str | None) -> str | None:
    """The model a session of `family` runs: the first of the `models` named for it that the family's list holds - a
    subagent's own request, its owner's setting for subagents, its task (the order of the first program,
    `agent_hub.models.access.DECIDED_MODEL`) -, else the family's named default (`FAMILY_DEFAULTS`; None only for a
    family that leaves the choice to its program)."""
    named = (model for model in models if model is not None and allows(family, model))
    return next(named, FAMILY_DEFAULTS.get(family))


def state_entry(program: str, family: str, *models: str | None) -> dict[str, Any]:
    """`program` of a session of a further agent program (module docstring); `models` are the models named for it, the
    first one first - without one of the family's list it runs the family's default (`session_model`)."""
    return {
        "model_id": session_model(family, *models),
        "models_allowed": [
            {"model_id": item.model_id, "context_window": item.context_window} for item in FAMILY_MODELS[family]
        ],
        **state_tools(program),
    }
