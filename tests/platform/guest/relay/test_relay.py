"""The relay-only model access of the further agent programs (``agent_guest.relay``, ADR-1027, ADR-538 section 3).

No network: the grant opener is a double; this guest stand has no boot key, so the real path ends in
``combination_unavailable`` detail ``relay``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_guest import relay

SESSION = "01a1ee56-5e00-7003-8f1b-340691d99f03"
SEALED = "c2VhbGVkLWdyYW50LWZvci10ZXN0cw"
GRANT = "grant-token-for-tests-0123456789"


class Opener:
    def __init__(self, grant: object = GRANT, fail: bool = False) -> None:
        self.grant = grant
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    def open(self, sealed: str, session_id: str) -> str:
        self.calls.append((sealed, session_id))
        if self.fail:
            raise ValueError("not sealed to this boot key")
        return self.grant  # type: ignore[return-value]


def body(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "relay_url": "https://relay.example.test/v1/relay",
        "sealed_grant": SEALED,
        "access": "subscription",
        "models_allowed": [{"model_id": "gpt-6-codex", "context_window": 400000}],
    }
    found.update(changes)
    return {name: value for name, value in found.items() if value is not None}


@pytest.fixture(autouse=True)
def no_opener() -> Iterator[None]:
    relay.install_opener(None)
    yield
    relay.install_opener(None)


def test_programs_map_to_their_families_and_only_the_further_ones_are_relay_only() -> None:
    assert relay.program_of(None).name == relay.CLAUDE_CODE
    assert relay.program_of("claude-code").relay_only is False
    assert relay.program_of("codex-app-server").family == "openai"
    assert relay.program_of("antigravity-cli").family == "google"
    assert relay.program_of("codex-app-server").relay_only and relay.program_of("antigravity-cli").relay_only
    assert relay.RELAY_FAMILIES == {"openai", "google"}


@pytest.mark.parametrize("name", ["claude", "codex", "", 3, "Antigravity-CLI"])
def test_an_unknown_program_is_refused_never_replaced(name: object) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.program_of(name)
    assert error.value.code == "request_invalid" and error.value.detail is None


@pytest.mark.parametrize("field", sorted(relay.PLAINTEXT_FIELDS))
def test_every_plaintext_credential_field_is_refused_even_with_an_opener(field: str) -> None:
    opener = Opener()
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(**{field: "Bearer sk-plaintext"}), "openai", SESSION, opener)
    assert error.value.code == "plaintext_refused"
    assert opener.calls == []


def test_a_plaintext_body_of_the_old_shape_is_refused() -> None:
    old = {
        "upstream_base_url": "https://api.example.test",
        "auth_header": "authorization",
        "auth_value": "Bearer sk-x",
        "extra_headers": [],
        "access": "api_key",
        "models_allowed": [],
    }
    with pytest.raises(relay.RelayError) as error:
        relay.refuse_plaintext(old)
    assert error.value.code == "plaintext_refused"
    relay.refuse_plaintext(body())


def test_without_the_boot_key_a_relay_provisioning_is_combination_unavailable_relay() -> None:
    assert relay.opener() is None
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(), "google", SESSION, relay.opener())
    assert (error.value.code, error.value.detail) == ("combination_unavailable", "relay")
    assert str(error.value) == "combination_unavailable:relay"


def test_an_opened_grant_points_the_upstream_at_the_relay_only() -> None:
    opener = Opener()
    credential = relay.parse_relay(body(), "openai", SESSION, opener)
    assert opener.calls == [(SEALED, SESSION)]
    assert (credential.scheme, credential.host, credential.port, credential.base_path) == (
        "https",
        "relay.example.test",
        None,
        "/v1/relay",
    )
    assert credential.family == "openai" and credential.policy.access == "subscription"
    assert credential.policy.context_window("gpt-6-codex") == 400000
    assert GRANT not in repr(credential) and "redacted" in repr(credential)


def test_a_loopback_relay_double_may_use_http_with_a_port() -> None:
    credential = relay.parse_relay(body(relay_url="http://127.0.0.1:8123/"), "google", SESSION, Opener())
    assert (credential.scheme, credential.port, credential.base_path) == ("http", 8123, "")


@pytest.mark.parametrize(
    "url",
    [
        "http://relay.example.test/v1",
        "ftp://relay.example.test/",
        "https://user@relay.example.test/",
        "https://:pw@relay.example.test/",
        "https://relay.example.test/?k=v",
        "https://relay.example.test/#f",
        "https:///nohost",
        "https://relay.example.test:99999/",
        7,
    ],
)
def test_a_relay_url_outside_the_rules_is_refused(url: object) -> None:
    opener = Opener()
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(relay_url=url), "openai", SESSION, opener)
    assert error.value.code == "request_invalid"
    assert opener.calls == []


@pytest.mark.parametrize("sealed", ["short", "has space in it 0123456789", 5])
def test_a_malformed_sealed_grant_is_refused(sealed: object) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(sealed_grant=sealed), "openai", SESSION, Opener())
    assert error.value.code == "request_invalid"


def test_missing_or_extra_fields_and_a_family_outside_the_relay_are_refused() -> None:
    for broken in (body(access=None), {**body(), "budget": {"usd_per_day": 1, "spent_usd": 0}}):
        with pytest.raises(relay.RelayError) as error:
            relay.parse_relay(broken, "openai", SESSION, Opener())
        assert error.value.code == "request_invalid"
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(), "claude", SESSION, Opener())
    assert error.value.code == "request_invalid"


@pytest.mark.parametrize("opener", [Opener(fail=True), Opener(grant="bad grant"), Opener(grant=None)])
def test_a_grant_that_does_not_open_is_combination_unavailable_relay(opener: Opener) -> None:
    with pytest.raises(relay.RelayError) as error:
        relay.parse_relay(body(), "openai", SESSION, opener)
    assert (error.value.code, error.value.detail) == ("combination_unavailable", "relay")


def test_the_installed_opener_is_the_only_one_and_can_be_removed() -> None:
    first, second = Opener(), Opener()
    relay.install_opener(first)
    relay.install_opener(second)
    assert relay.opener() is second
    relay.install_opener(None)
    assert relay.opener() is None


def test_upstream_headers_drop_every_session_credential_and_add_only_the_grant() -> None:
    credential = relay.parse_relay(body(), "google", SESSION, Opener())
    incoming = [
        ("Authorization", "Bearer session-token"),
        ("x-api-key", "session-token"),
        ("X-Goog-Api-Key", "session-token"),
        ("Cookie", "a=b"),
        ("Connection", "keep-alive, X-Hop"),
        ("X-Hop", "1"),
        ("X-Smuggled", "a\r\nAuthorization: Bearer evil"),
        ("Content-Type", "application/json"),
        ("Accept", "text/event-stream"),
    ]
    assert credential.upstream_headers(incoming) == [
        ("Content-Type", "application/json"),
        ("Accept", "text/event-stream"),
        ("Authorization", f"Bearer {GRANT}"),
    ]
    assert credential.wire == "gemini"
    assert relay.parse_relay(body(), "openai", SESSION, Opener()).wire == "openai-responses"
