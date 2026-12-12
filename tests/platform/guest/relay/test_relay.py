"""The program and access rules of the further agent programs (``agent_guest.relay``, ADR-1027, ADR-538 section 3)."""

from __future__ import annotations

import pytest

from agent_guest import relay

RELAY_FORM = {"relay": {"grant_id": "g", "sealed": "s"}, "access": "api_key", "models_allowed": []}
"""The relay form of a provisioning (``relay_grant``): the session grant, no provider credential."""


@pytest.fixture
def without_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway without the relay upstream (a guest before the relay of ADR-538 section 3a)."""
    monkeypatch.setattr(relay, "relay_upstream", lambda: False)


def test_programs_map_to_their_families_and_only_the_further_ones_are_relay_only() -> None:
    assert relay.program_of(None).name == relay.CLAUDE_CODE
    assert relay.program_of("claude-code").relay_only is False
    assert relay.program_of("codex-app-server").family == "openai"
    assert relay.program_of("antigravity-cli").family == "google"
    assert relay.program_of("codex-app-server").relay_only
    assert relay.program_of("antigravity-cli").relay_only
    assert {"openai", "google"} == relay.RELAY_FAMILIES


@pytest.mark.parametrize("name", ["claude", "codex", "", 3, "Antigravity-CLI"])
def test_an_unknown_program_is_refused_never_replaced(name: object) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.program_of(name)
    assert error.value.code == "request_invalid"
    assert error.value.detail is None


@pytest.mark.parametrize("field", sorted(relay.PLAINTEXT_FIELDS))
@pytest.mark.parametrize("family", ["openai", "google"])
def test_every_plaintext_credential_field_is_refused_for_a_relay_family(field: str, family: str) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.refuse_plaintext(family, {field: "Bearer sk-plaintext", "access": "api_key"})
    assert error.value.code == "plaintext_refused"
    with pytest.raises(relay.RelayError):  # also next to a grant: the relay form carries no credential field
        relay.refuse_plaintext(family, {**RELAY_FORM, field: "Bearer sk-plaintext"})


@pytest.mark.parametrize("family", ["openai", "google"])
def test_a_relay_family_takes_only_the_relay_form(family: str) -> None:
    """A provisioning without the session grant is refused even when it names no credential field: the relay form is
    the only one a relay-only family takes (ADR-1027, E-62)."""
    relay.refuse_plaintext(family, RELAY_FORM)
    with pytest.raises(relay.RelayError) as error:
        relay.refuse_plaintext(family, {"access": "api_key", "models_allowed": []})
    assert error.value.code == "plaintext_refused"


def test_the_first_family_keeps_its_provisioning_and_a_relay_body_passes() -> None:
    relay.refuse_plaintext("claude", {"auth_value": "Bearer x"})
    relay.refuse_plaintext("claude", RELAY_FORM)
    relay.refuse_plaintext("openai", RELAY_FORM)


@pytest.mark.parametrize("program", ["codex-app-server", "antigravity-cli"])
@pytest.mark.parametrize("access", ["api_key", "subscription", "platform"])
def test_without_the_relay_upstream_a_relay_only_program_is_combination_unavailable_relay(
    without_upstream: None, program: str, access: str
) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.access_check(relay.program_of(program), access)
    assert (error.value.code, error.value.detail, str(error.value)) == (
        "combination_unavailable",
        "relay",
        "combination_unavailable:relay",
    )


@pytest.mark.parametrize("program", ["codex-app-server", "antigravity-cli"])
def test_a_subscription_stays_refused_with_the_relay_upstream(program: str) -> None:
    assert relay.relay_upstream() is True  # the relay of ADR-538 section 3a is connected
    with pytest.raises(relay.RelayError) as error:
        relay.access_check(relay.program_of(program), "subscription")
    assert error.value.detail == "relay"
    relay.access_check(relay.program_of(program), "api_key")


def test_the_first_program_needs_no_relay(without_upstream: None) -> None:
    relay.access_check(relay.program_of(None), "subscription")
