"""The field `default_models` of the device state's `decisions` (ADR-820 section 4, rule E-76;
`<area>/decisions.py:FIELDS`, `agent_hub.device.decisions.compose`; decisions/CLI-355.md decision 9).

A session of the first agent program that names no model runs the program's own default, and the program chooses
between its default Opus and Sonnet model by itself. Which models those are the hub decides, not the device: the
catalog's `first_program_defaults` `{opus, sonnet}` (`agent_hub.config.ModelCatalog.first_program_defaults`), the same
for every device. The runner gives them to the guest of every start of the first program on `subscription` or
`api_key` access as the program's two default-model variables (`agent_runner.sessions.start.model_body`), a local
subagent included, which starts before the device state lists it; the platform access sets every model slot to its
chosen model instead, and a session with a chosen model still gets exactly that model by ID.

No binding: a session without a chosen model stays unbound in the hub (`agent_hub.models.access.bound_model`), as
before. No statement: the catalog is the hub's configuration, read once at start (ADR-1191). A catalog without the
field sends none, and the runner then refuses such a start (`decision_missing default_models.opus`).
"""

from __future__ import annotations

from agent_hub.device.decisions import OMIT, DecisionRequest

FIELD = "default_models"


def provide(request: DecisionRequest) -> object:
    """`default_models` `{opus, sonnet}` of the catalog (module docstring); left out without the catalog's field."""
    found = request.state.config.model_catalog.first_program_defaults()
    if found is None:
        return OMIT
    return {"opus": found["opus"], "sonnet": found["sonnet"]}


FIELDS = {FIELD: provide}
