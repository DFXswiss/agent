"""The two variables of the core repositories (ADR-1137 section 1, `agent_hub.config`)."""

from __future__ import annotations

import pytest

from agent_hub import config
from agent_hub.config import ConfigError, load_config
from tests.platform.hub.conftest import hub_environ

ORG = "01a2742e-0000-7000-8000-0000000000aa"


def test_without_the_variables_no_organization_and_no_alias_are_set() -> None:
    loaded = load_config(hub_environ())
    assert loaded.core_repos_org is None
    assert dict(loaded.core_repo_aliases) == {}


def test_the_organization_and_the_aliases_are_read() -> None:
    loaded = load_config(
        hub_environ(
            AGENT_HUB_CORE_REPOS_ORG=ORG,
            AGENT_HUB_CORE_REPO_ALIASES="api=DFXswiss/Backend, internal=DFXswiss/notes",
        )
    )
    assert loaded.core_repos_org == ORG
    assert dict(loaded.core_repo_aliases) == {"api": "dfxswiss/backend", "internal": "dfxswiss/notes"}
    assert {config.CORE_REPOS_ORG, config.CORE_REPO_ALIASES} <= config.KNOWN_VARIABLES


@pytest.mark.parametrize("value", ["not-a-uuid", ORG.upper(), ORG + " "])
def test_an_organization_that_is_no_lower_case_uuid_stops_the_start(value: str) -> None:
    with pytest.raises(ConfigError, match="AGENT_HUB_CORE_REPOS_ORG must be an organization ID"):
        load_config(hub_environ(AGENT_HUB_CORE_REPOS_ORG=value))


@pytest.mark.parametrize("value", ["api", "api=", "=DFXswiss/x", "Api=DFXswiss/x", "api=no-slash", "api=a/b,"])
def test_an_alias_list_out_of_form_stops_the_start_without_naming_a_value(value: str) -> None:
    with pytest.raises(ConfigError, match="AGENT_HUB_CORE_REPO_ALIASES must be") as raised:
        load_config(hub_environ(AGENT_HUB_CORE_REPO_ALIASES=value))
    assert "DFXswiss" not in str(raised.value)


def test_an_alias_named_twice_stops_the_start() -> None:
    with pytest.raises(ConfigError, match="names an alias twice"):
        load_config(hub_environ(AGENT_HUB_CORE_REPO_ALIASES="api=a/b,api=c/d"))
