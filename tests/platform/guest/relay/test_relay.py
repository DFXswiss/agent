"""The program and access rules of the further agent programs (``agent_guest.relay``, ADR-1027, ADR-538 section 3;
owner decision of 2026-12-14: the second program takes the relay form or its direct form like the first program, the
third stays relay-only)."""

from __future__ import annotations

import pytest

from agent_guest import relay

RELAY_FORM = {"relay": {"grant_id": "g", "sealed": "s"}, "access": "api_key", "models_allowed": []}
"""The relay form of a provisioning (``relay_grant``): the session grant, no provider credential."""
DIRECT_FORM = {
    "upstream_base_url": "https://api.provider.example",
    "auth_header": "authorization",
    "auth_value": "Bearer sk-plaintext",
    "extra_headers": [],
    "wire": "openai-responses",
    "access": "api_key",
    "models_allowed": [],
}
"""The direct form of the second program's family (``agent_runner.model.provision``)."""


@pytest.fixture
def without_upstream(monkeypatch: pytest.MonkeyPatch) -> None:
    """A gateway without the relay upstream (a guest before the relay of ADR-538 section 3a)."""
    monkeypatch.setattr(relay, "relay_upstream", lambda: False)


def test_programs_map_to_their_families_and_only_the_third_is_relay_only() -> None:
    assert relay.program_of(None).name == relay.CLAUDE_CODE
    assert relay.program_of("claude-code").relay_only is False
    assert relay.program_of("codex-app-server").family == "openai"
    assert relay.program_of("antigravity-cli").family == "google"
    assert relay.program_of("codex-app-server").relay_only is False  # owner decision of 2026-12-14
    assert relay.program_of("codex-app-server").wire == "openai-responses"
    assert relay.program_of("antigravity-cli").relay_only
    assert relay.RELAY_FAMILIES == {"google"}
    assert relay.DIRECT_WIRES == {"claude": None, "openai": "openai-responses"}


@pytest.mark.parametrize("name", ["claude", "codex", "", 3, "Antigravity-CLI"])
def test_an_unknown_program_is_refused_never_replaced(name: object) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.program_of(name)
    assert error.value.code == "request_invalid"
    assert error.value.detail is None


@pytest.mark.parametrize("field", sorted(relay.PLAINTEXT_FIELDS))
def test_every_plaintext_credential_field_is_refused_for_the_relay_family(field: str) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.refuse_plaintext("google", {field: "Bearer sk-plaintext", "access": "api_key"})
    assert error.value.code == "plaintext_refused"


@pytest.mark.parametrize("field", sorted(relay.PLAINTEXT_FIELDS))
@pytest.mark.parametrize("family", ["claude", "openai", "google"])
def test_the_relay_form_carries_no_credential_field_for_any_family(field: str, family: str) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.refuse_plaintext(family, {**RELAY_FORM, field: "Bearer sk-plaintext"})
    assert error.value.code == "plaintext_refused"


def test_the_relay_family_takes_only_the_relay_form() -> None:
    """A provisioning without the session grant is refused even when it names no credential field: the relay form is
    the only one the relay-only family takes (ADR-1027, E-62)."""
    relay.refuse_plaintext("google", RELAY_FORM)
    for body in ({"access": "api_key", "models_allowed": []}, DIRECT_FORM, {**DIRECT_FORM, "wire": None}):
        with pytest.raises(relay.RelayError) as error:
            relay.refuse_plaintext("google", body)
        assert error.value.code == "plaintext_refused"


def test_the_second_family_takes_the_relay_form_and_its_own_direct_form() -> None:
    relay.refuse_plaintext("openai", RELAY_FORM)
    relay.refuse_plaintext("openai", DIRECT_FORM)
    without = {name: value for name, value in DIRECT_FORM.items() if name != "wire"}
    for body in (without, {**without, "auth_header": "x-api-key"}, {**DIRECT_FORM, "wire": "gemini"}):
        with pytest.raises(relay.RelayError) as error:  # a body of another family never reaches its route
            relay.refuse_plaintext("openai", body)
        assert error.value.code == "wire_mismatch"


def test_the_first_family_keeps_its_provisioning_and_takes_no_other_wire() -> None:
    relay.refuse_plaintext("claude", {"auth_value": "Bearer x"})
    relay.refuse_plaintext("claude", RELAY_FORM)
    with pytest.raises(relay.RelayError) as error:  # the second program's key never goes to the first's upstream
        relay.refuse_plaintext("claude", DIRECT_FORM)
    assert error.value.code == "wire_mismatch"


@pytest.mark.parametrize("access", ["api_key", "subscription", "platform"])
def test_without_the_relay_upstream_the_relay_only_program_is_combination_unavailable_relay(
    without_upstream: None, access: str
) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.access_check(relay.program_of("antigravity-cli"), access)
    assert (error.value.code, error.value.detail, str(error.value)) == (
        "combination_unavailable",
        "relay",
        "combination_unavailable:relay",
    )


def test_a_subscription_of_the_relay_only_program_stays_refused_with_the_relay_upstream() -> None:
    assert relay.relay_upstream() is True  # the relay of ADR-538 section 3a is connected
    with pytest.raises(relay.RelayError) as error:
        relay.access_check(relay.program_of("antigravity-cli"), "subscription")
    assert error.value.detail == "relay"
    relay.access_check(relay.program_of("antigravity-cli"), "api_key")


@pytest.mark.parametrize("program", [None, "codex-app-server"])
@pytest.mark.parametrize("access", ["api_key", "subscription"])
def test_the_first_and_the_second_program_need_no_relay(
    without_upstream: None, program: str | None, access: str
) -> None:
    """The second program starts with either access kind, also without the relay: its subscription token stays with
    the gateway like the first program's (owner decision of 2026-12-14)."""
    relay.access_check(relay.program_of(program), access)
