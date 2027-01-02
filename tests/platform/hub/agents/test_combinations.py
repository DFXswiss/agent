"""U-HUB-combinations (ADR-1027): the one table of allowed agent programs, provider families and access kinds, its
lookups, the refusal pointers, the model of a combination and what `GET /v1/workgroups/{wg}` publishes."""

from __future__ import annotations

import pytest

from agent_hub.agents import combinations, retirement
from agent_hub.agents.combinations import ALLOWED, Combination
from agent_hub.config import ModelCatalog
from agent_hub.errors import HubError
from agent_hub.sessions import compaction

CATALOG = ModelCatalog(
    platform_default="vendor/platform-model",
    allowed={"subscription": ("sub-model",), "api_key": ("key-model",), "platform": ("vendor/platform-model",)},
    document={},
)


def test_the_table_holds_exactly_the_owners_combinations() -> None:
    """The owner's decisions 2 to 5 of 2026-12-12: seven rows, nothing else."""
    assert [(item.program, item.family, item.kind) for item in ALLOWED] == [
        ("claude-code", "claude", "subscription"),
        ("claude-code", "claude", "api_key"),
        ("claude-code", "openrouter", "platform"),
        ("codex-app-server", "openai", "subscription"),
        ("codex-app-server", "openai", "api_key"),
        ("antigravity-cli", "google", "subscription"),
        ("antigravity-cli", "google", "api_key"),
    ]
    assert not hasattr(combinations, "DEFAULT")  # the migrated default is the creator's current access (defaults)
    # the owner decision of 2026-12-14: the second program's family runs like the first program's, never relayed
    assert {"google"} == combinations.RELAYED_FAMILIES
    assert {"openai", "google"} == combinations.PROGRAM_FAMILIES
    # only the subscription of the relayed family waits for the owner (ADR-1027 section 12 b and c)
    assert {ALLOWED[5]} == combinations.OPEN
    assert combinations.RUNTIME_FEATURES == {
        "codex-app-server": "agent.codex-app-server",
        "antigravity-cli": "agent.antigravity-cli",
    }


def test_a_combination_that_waits_for_the_owner_is_refused_with_the_one_detail_key() -> None:
    for item in ALLOWED:
        if item in combinations.OPEN:
            with pytest.raises(HubError) as error:
                combinations.refuse_open(item)
            found = (error.value.code, error.value.detail)
            assert found == ("combination_unavailable", {"reason": "owner_decision_open"})
        else:
            combinations.refuse_open(item)
    assert combinations.unavailable("feature_off").detail == {"reason": "feature_off"}


def test_find_names_only_rows_of_the_table() -> None:
    assert combinations.find("codex-app-server", "openai", "api_key") == ALLOWED[4]
    assert combinations.find("claude-code", "openai", "api_key") is None
    assert combinations.find("codex-app-server", "openai", "platform") is None
    assert combinations.find(None, None, None) is None


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (("claude-code", "claude", "api_key"), []),
        (("other", "claude", "api_key"), ["/agent_program"]),
        (("claude-code", 7, "x"), ["/provider_family", "/access_kind"]),
        ((None, None, None), ["/agent_program", "/provider_family", "/access_kind"]),
        (("claude-code", "google", "api_key"), ["/provider_family", "/access_kind"]),
        (("codex-app-server", "openai", "platform"), ["/access_kind"]),
        (("claude-code", "openrouter", "subscription"), ["/access_kind"]),
    ],
)
def test_pointers_name_what_is_wrong(values: tuple[object, object, object], expected: list[str]) -> None:
    assert combinations.pointers(*values) == expected


def test_pointers_carry_a_prefix() -> None:
    assert combinations.pointers("x", "claude", "api_key", "/agent_default") == ["/agent_default/agent_program"]


def test_the_model_of_a_combination(monkeypatch: pytest.MonkeyPatch) -> None:
    # a day on which the API still ran the model the subscription refuses
    monkeypatch.setattr(retirement, "today", lambda: "2026-06-01")
    claude_key, platform, relayed = ALLOWED[1], ALLOWED[2], ALLOWED[3]
    # the second program's family takes a model of its table although it is no relayed family any more
    assert not relayed.relayed
    assert relayed.further
    assert combinations.model_allowed(CATALOG, relayed, "gpt-6.2-sol")
    # a model of the table its access kind does not run is not the combination's, as for the first program's catalog
    assert not combinations.model_allowed(CATALOG, relayed, "gpt-5.2-codex")
    assert combinations.model_allowed(CATALOG, ALLOWED[4], "gpt-5.2-codex")
    monkeypatch.setattr(retirement, "today", lambda: "2026-07-23")  # the end day of the API
    assert not combinations.model_allowed(CATALOG, ALLOWED[4], "gpt-5.2-codex")
    assert combinations.model_allowed(CATALOG, ALLOWED[6], "gemini-4-neon-high")
    assert combinations.model_allowed(CATALOG, claude_key, None)
    assert combinations.model_allowed(CATALOG, claude_key, "key-model")
    # a model of another access kind of the same program is not the combination's
    assert not combinations.model_allowed(CATALOG, claude_key, "sub-model")
    assert combinations.model_allowed(CATALOG, platform, "vendor/platform-model")
    assert combinations.model_allowed(CATALOG, relayed, None)
    assert not combinations.model_allowed(CATALOG, relayed, "key-model")
    assert not combinations.model_allowed(CATALOG, Combination("claude-code", "claude", "unknown"), "key-model")


def test_a_combination_as_json_and_its_properties() -> None:
    assert ALLOWED[5].as_json(None) == {
        "agent_program": "antigravity-cli",
        "provider_family": "google",
        "access_kind": "subscription",
        "model_id": None,
    }
    assert ALLOWED[0].as_json("m")["model_id"] == "m"
    assert (ALLOWED[0].runtime_feature, ALLOWED[0].relayed) == (None, False)
    assert (ALLOWED[6].runtime_feature, ALLOWED[6].relayed) == ("agent.antigravity-cli", True)
    assert (ALLOWED[4].runtime_feature, ALLOWED[4].relayed, ALLOWED[4].further) == (
        "agent.codex-app-server",
        False,
        True,
    )
    assert [item.credential_kind for item in ALLOWED[3:]] == [
        "openai_subscription",
        "openai_api_key",
        "google_subscription",
        "google_api_key",
    ]


def test_published_lists_every_row_with_its_runtime_and_relay() -> None:
    found = combinations.published()
    assert len(found) == len(ALLOWED)
    assert found[0] == {
        "agent_program": "claude-code",
        "provider_family": "claude",
        "access_kind": "subscription",
        "runtime_feature": None,
        "relayed": False,
        "held": None,
        "early_compaction": True,
    }
    assert found[3] == {
        "agent_program": "codex-app-server",
        "provider_family": "openai",
        "access_kind": "subscription",
        "runtime_feature": "agent.codex-app-server",
        "relayed": False,
        "held": None,
        "early_compaction": True,
    }
    # the program without a setting to compact a conversation early, as the one rule holds it (ADR-5798)
    without = {row["agent_program"] for row in found if not row["early_compaction"]}
    assert without == {item.program for item in ALLOWED if compaction.setting_of(item.program) is None}
    assert without == {"antigravity-cli"}
    assert found[5]["held"] == "owner_decision_open"
    # held exactly where the hub refuses the combination (`OPEN`), from the one table
    held = {(row["agent_program"], row["provider_family"], row["access_kind"]) for row in found if row["held"]}
    assert held == {(item.program, item.family, item.kind) for item in combinations.OPEN}
    assert [row["held"] for row in found].count(None) == len(ALLOWED) - 1
