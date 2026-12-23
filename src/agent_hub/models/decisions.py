"""The fields `default_models` and `model_guest_changes` of the device state's `decisions` (ADR-820 section 4, rule
E-76; `<area>/decisions.py:FIELDS`, `agent_hub.device.decisions.compose`; decisions/CLI-355.md decision 9 and its
amendment of 2026-12-23).

A session of the first agent program that names no model runs the program's own default, and the program chooses
between its default Opus and Sonnet model by itself. Which models those are the hub decides, not the device: the
catalog's `first_program_defaults` `{opus, sonnet}` (`agent_hub.config.ModelCatalog.first_program_defaults`), the same
for every device. The runner gives them to the guest of every start of the first program on `subscription` or
`api_key` access as the program's two default-model variables (`agent_runner.sessions.start.model_body`), a local
subagent included, which starts before the device state lists it; the platform access sets every model slot to its
chosen model instead, and a session with a chosen model still gets exactly that model by ID.

`model_guest_changes` names, for each model whose catalog entry has `requires_guest_change`, the guest contract change
a VM's golden must hold for the first program to know that model (`ModelCatalog.guest_changes`; the two 5.6 models need
`CLI-355-default-models`, the golden with the program that knows them). Only the runner knows which VM, and so which
golden, a start goes to, so the hub sends the rule and the runner applies it to the VM it starts on: it passes such a
model to no guest without the change - a required model fails the start visibly, and so does a role or executor model,
which the hub binds with the session's first order (`agent_hub.models.access.bind`); only an unbound preference is left
out (`agent_runner.sessions.start.known_model`). Always sent, empty when no model names a change, so a runner of the
amendment refuses a start without it (`decision_missing model_guest_changes`) instead of assuming any guest knows every
model.

No binding: a session without a chosen model stays unbound in the hub (`agent_hub.models.access.bound_model`), as
before. No statement: the catalog is the hub's configuration, read once at start, and both values are computed there
(ADR-1191). A catalog without `first_program_defaults` sends no `default_models`, and the runner then refuses such a
start (`decision_missing default_models.opus`).
"""

from __future__ import annotations

from agent_hub.device.decisions import OMIT, DecisionRequest

FIELD = "default_models"
GUEST_CHANGES = "model_guest_changes"


def provide(request: DecisionRequest) -> object:
    """`default_models` `{opus, sonnet}` of the catalog (module docstring); left out without the catalog's field."""
    found = request.state.config.model_catalog.first_program_defaults()
    if found is None:
        return OMIT
    return {"opus": found["opus"], "sonnet": found["sonnet"]}


def guest_changes(request: DecisionRequest) -> object:
    """`model_guest_changes` `{model_id: change}` of the catalog (module docstring); `{}` when no model names one."""
    return dict(request.state.config.model_catalog.guest_changes())


FIELDS = {FIELD: provide, GUEST_CHANGES: guest_changes}
