"""What the hub decides for a session of the second and the third agent program (ADR-1027 sections 6, 7 and 9; rule
E-76: a device decides nothing the hub can decide).

Two tables, the only place of these facts:

- `FAMILY_MODELS` - per relayed provider family (`openai`, `google`) the models a task may name, their context windows
  and the access kinds whose provider runs each of them (`FamilyModel.kinds`): the family's allow-list per access kind,
  as the catalog's `allowed` lists are the first program's. A task's model (`combinations.model_allowed`, the pin's and
  the `subagent.request`'s check) is one of them that its access kind runs, or none. The gateway of the session's guest
  admits only a model of the list the hub names for the session's access kind (`state_entry`,
  `agent_guest.relay_gateway.through_relay`). A task without a model runs the family's named default (`FAMILY_DEFAULTS`,
  ADR-1027 amendments of 2026-12-13 and 2026-12-28): the session always names a listed model, because a program's own
  default need not be on the list (the second program's pinned version defaults to a model the list does not hold). A
  family without a named default (`google`) leaves the choice to its program, whose own default is on the list (ADR-1027
  section 12 e).
- `PROGRAM_TOOLS` - per agent program the tool kinds a session may be allowed (`permitted_kinds`: the guest answers a
  permission request of another kind with the program's reject option) and the program's built-in tools switched off
  for the session (`disabled_tools`), and whether it can be told to compact a conversation at a number of tokens
  (`compacts_at_limit`, ADR-5798; no part of the two tool lists).
  The second program asks only for file changes (its approval policy is
  `untrusted` and its own sandbox off, `danger-full-access`, both fixed by the guest; ADR-1027 amendment of
  2026-12-13): the guest decides each of them by the session's path check, so both lists stay empty. The guest keeps
  only the check of each location of a request against its policy (like GU-04 for the first program) and refuses a
  start without these lists (`decision_missing`).

**The default model, one rule for both programs** (ADR-1027 amendment of 2026-12-28): a program's platform default is
a model every access kind of the program runs. The first program's is the catalog's `first_program_defaults`
(`claude-opus-5-6` as its Opus model), which the catalog check requires to be allowed for `api_key` and `subscription`
(`agent_hub.config._first_program_defaults`); the second program's is `FAMILY_DEFAULTS`, which the same check requires
to run on both kinds of its family (`agent_hub.config._further_program_defaults`, `default_runs_everywhere`), so the
hub does not start with a default of either program that an access refuses.
A model a kind's provider refuses (`gpt-5.2-codex` on a subscription login: the provider retired it for its own
sign-in) is no model of that kind: no session of that kind is bound to it, no task of that kind may name it, and the
model picker does not offer it there (`agent_hub.models.choice`).

`state_entry` is the `program` of a session in `GET /v1/device/state` (`agent_hub.sessions.device_state`): the model
the session runs (`model_id`, `session_model`: null only for a family without a named default), the family's
allow-list for the session's access kind and the two tool lists. The runner carries the model and the list into the
relay form of the session's provisioning and the tool lists into the guest's start, choosing nothing itself
(`agent_runner.sessions.desired.Program`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_hub.agents import retirement

OPENAI, GOOGLE = "openai", "google"
CODEX_APP_SERVER, ANTIGRAVITY_CLI = "codex-app-server", "antigravity-cli"
"""The relayed families and the further programs (the names of `agent_hub.agents.combinations`, which imports this
module for `model_allowed`)."""
SUBSCRIPTION, API_KEY = "subscription", "api_key"
"""The access kinds of the further programs' families (`agent_hub.agents.combinations.ALLOWED`)."""
BOTH = frozenset({SUBSCRIPTION, API_KEY})


@dataclass(frozen=True)
class FamilyModel:
    model_id: str
    context_window: int
    kinds: frozenset[str] = BOTH
    """The access kinds whose provider runs the model (module docstring); both unless the provider refuses it for
    one."""
    retires: str | None = None
    """The day the provider retires the model for the `kinds` left (`agent_hub.agents.retirement`), as in the model
    catalog; None while it names none."""

    def runs(self, kind: str | None = None) -> bool:
        """The provider runs the model now - with `kind`, for that access kind."""
        return (kind is None or kind in self.kinds) and not retirement.ended(self.retires)


FAMILY_MODELS: dict[str, tuple[FamilyModel, ...]] = {
    OPENAI: (
        FamilyModel("gpt-6.2-sol", 1_050_000),
        FamilyModel("gpt-6.3-astra", 1_050_000),
        FamilyModel("gpt-5.2-codex", 400_000, frozenset({API_KEY}), retires="2026-07-23"),
    ),
    GOOGLE: (
        FamilyModel("gemini-4-neon-low", 524_288),
        FamilyModel("gemini-4-neon-medium", 524_288),
        FamilyModel("gemini-4-neon-high", 524_288),
        FamilyModel("gemini-4-neon-xhigh", 524_288),
    ),
}
"""The models of each relayed family (module docstring). `gemini-4-neon-medium` is the third program's own default
(ADR-1027 section 12 e); the context window of the family is up to 512K (ADR-1027, "Sources"). `gpt-6.2-sol` is the
newest Sol model and the family's default (`FAMILY_DEFAULTS`); `gpt-6.3-astra` is the preferred Review 2 model of
`develop` (ADR-1882); both run on a subscription login and an API key, with the context window their provider documents
(1,050,000 tokens). `gpt-5.2-codex` runs on no access any more: the provider retired it for a subscription login on
2026-04-14 (each such request is a `400`) and for the API on 2026-07-23 (`FamilyModel.retires`). It stays in the table
so that a model stored before is known as one of this family and passed over. A model of the table must also run on the
pinned program: its provider names the pinned version 0.166.0 as the least for `gpt-6.2-sol`, while the older Sol model
`gpt-6.1-sol` needs a newer one and is left out (ADR-1027 amendment of 2026-12-28, point 1). Listing a model grants no
access. The label, the retirement day, the output limit and the list prices of the family `openai` stand in the model
catalog (`contracts/model-catalog.example.json`), which offers none of these models."""

FAMILY_DEFAULTS: dict[str, str | None] = {OPENAI: "gpt-6.2-sol", GOOGLE: None}
"""The model a session of a family runs when its task names none (module docstring): one of `FAMILY_MODELS` that
every access kind of the family runs (`default_runs_everywhere`), or None where the program's own default is on the
family's list."""


@dataclass(frozen=True)
class Tools:
    permitted_kinds: tuple[str, ...]
    disabled_tools: tuple[str, ...]
    compacts_at_limit: bool = False
    """The program has a setting that compacts a conversation exactly at the number of tokens it is given; False: it has
    none that works at its pinned version (ADR-5798). The number itself is `agent_hub.sessions.compaction`'s."""


PROGRAM_TOOLS: dict[str, Tools] = {
    CODEX_APP_SERVER: Tools((), (), compacts_at_limit=True),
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


def further(program: str | None) -> Tools | None:
    """The row of a further agent program (`PROGRAM_TOOLS`), None for every other one and for none."""
    return None if program is None else PROGRAM_TOOLS.get(program)


def allows(family: str, model: str, kind: str | None = None) -> bool:
    """`model` is one of the relayed family's models (`FAMILY_MODELS`) its provider runs now; with `kind`, one that
    access kind's provider runs (`FamilyModel.runs`)."""
    return any(item.model_id == model and item.runs(kind) for item in FAMILY_MODELS.get(family, ()))


def offered(model: str) -> bool:
    """`model` is a model of some relayed family (`agent_hub.models.allowed.check_task`)."""
    return any(allows(family, model) for family in FAMILY_MODELS)


def known(model: str) -> bool:
    """`model` stands in the table of some relayed family, also one its provider retired."""
    return any(item.model_id == model for items in FAMILY_MODELS.values() for item in items)


def retired() -> list[str]:
    """The models of the relayed families their providers retired, in the order of the table."""
    return [item.model_id for items in FAMILY_MODELS.values() for item in items if retirement.ended(item.retires)]


def default_runs_everywhere(family: str, kinds: frozenset[str]) -> bool:
    """The family's named default runs on every one of `kinds` (module docstring, the one rule of a default); a family
    without a named default leaves the choice to its program and passes."""
    default = FAMILY_DEFAULTS.get(family)
    # the end day is not asked: the hub never refuses to start because a day came
    listed = {item.model_id: item.kinds for item in FAMILY_MODELS.get(family, ())}
    return default is None or kinds <= listed.get(default, frozenset())


def state_tools(program: str) -> dict[str, list[str]]:
    """The tool lists of a further program as the guest's start takes them (`tools`, module docstring)."""
    tools = PROGRAM_TOOLS[program]
    return {"permitted_kinds": list(tools.permitted_kinds), "disabled_tools": list(tools.disabled_tools)}


def session_model(family: str, *models: str | None, kind: str | None = None) -> str | None:
    """The model a session of `family` on the access kind `kind` runs: the first of the `models` named for it that the
    family's list holds for that kind - a subagent's own request, its owner's setting for subagents, its task (the
    order of the first program, `agent_hub.models.access.DECIDED_MODEL`) -, else the family's named default
    (`FAMILY_DEFAULTS`; None only for a family that leaves the choice to its program). A model the kind's provider
    refuses or retired is passed over like one of another family, so no session is bound to it."""
    named = (model for model in models if model is not None and allows(family, model, kind))
    return next(named, FAMILY_DEFAULTS.get(family))


def state_entry(program: str, family: str, *models: str | None, kind: str | None = None) -> dict[str, Any]:
    """`program` of a session of a further agent program (module docstring); `models` are the models named for it, the
    first one first - without one of the family's list for `kind` it runs the family's default (`session_model`). The
    allow-list holds the models `kind` runs (all of the family's without a kind)."""
    return {
        "model_id": session_model(family, *models, kind=kind),
        "models_allowed": [
            {"model_id": item.model_id, "context_window": item.context_window}
            for item in FAMILY_MODELS[family]
            if item.runs(kind)
        ],
        **state_tools(program),
    }
