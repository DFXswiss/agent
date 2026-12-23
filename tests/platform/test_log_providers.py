"""The one closed list of the provider families that production logs may reach (ADR-775 section 3 as amended on
2026-12-23), kept equal on both sides.

The owner's decision of 2026-12-23: "wir unterscheiden nicht zwischen claude und astra, ist exakt das selbe, da soll es
keiunen unterschied in der behandlung geben". The hub (`agent_hub.agents.combinations.LOG_PROVIDERS`) and the runner
(`agent_runner.model.provision.LOG_PROVIDERS`) may share no module (`test_import_boundaries`), so each keeps the list
and this test keeps both equal: a family added on one side only fails here, never silently on a device.
"""

from __future__ import annotations

from agent_hub.agents import combinations
from agent_runner.loki import access as runner_logs
from agent_runner.model import access as runner_access
from agent_runner.model import provision


def test_hub_and_runner_keep_the_same_closed_list() -> None:
    assert combinations.LOG_PROVIDERS == provision.LOG_PROVIDERS == frozenset({"claude", "openai"})
    assert combinations.LOG_KINDS == provision.ACCESS_KINDS == runner_logs.PERMITTED_ACCESS


def test_hub_and_runner_judge_every_family_and_kind_alike() -> None:
    families = {*combinations.FAMILIES, "unknown", None}
    for family in families:
        for kind in (*combinations.ACCESS_KINDS, "unknown"):
            assert combinations.logs_permitted(family, kind) is runner_access.logs_permitted(kind, family), (
                family,
                kind,
            )
    # the runner's label of an organization's subscription is its kind `subscription`
    assert runner_access.logs_permitted(runner_access.OPERATOR, "claude")
    assert runner_access.logs_permitted(runner_access.OPERATOR, "openai")
    assert not runner_access.logs_permitted(runner_access.OPERATOR, "openrouter")


def test_the_programs_of_the_runner_are_those_of_the_hubs_combinations() -> None:
    """`provision.LOG_PROGRAMS` (the runner's `runner.session.agent_program` check) names exactly the programs whose
    combinations the hub admits: the first and the second program, never the relayed third."""
    hub = {item.program for item in combinations.ALLOWED if combinations.logs_permitted(item.family, item.kind)}
    assert provision.LOG_PROGRAMS == hub == {"claude-code", "codex-app-server"}
