"""U-RUN-relay (ADR-538 section 3a): the wires and the families of the central model relay - routes, the model of a
request, refusals, the quota windows of an answer, the error shape, and the one place where a credential enters a
request."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from agent_runner.relay import families, wires

WIRE = wires.ANTHROPIC_MESSAGES
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def test_the_messages_wire_serves_its_two_routes_only() -> None:
    assert WIRE.route("POST", "/v1/messages")
    assert WIRE.route("POST", "/v1/messages/count_tokens")
    assert not WIRE.route("GET", "/v1/messages")
    assert not WIRE.route("POST", "/v1/models")
    assert not WIRE.route("POST", "/v1/messages/")


@pytest.mark.parametrize(
    ("body", "model"),
    [
        (b'{"model":"claude-opus-5-5"}', "claude-opus-5-5"),
        (b'{"model":"bad model"}', None),
        (b'{"model":3}', None),
        (b"[]", None),
        (b"not json", None),
        (b"\xff", None),
    ],
)
def test_the_model_of_a_request(body: bytes, model: str | None) -> None:
    assert WIRE.model_of("/v1/messages", body) == model


def error(message: object) -> bytes:
    return json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": message}}).encode()


@pytest.mark.parametrize(
    ("status", "body", "refusal"),
    [
        (400, error("Usage credits are required for this model."), "model_not_in_plan"),
        (403, error("This model is not included in your plan"), "model_not_in_plan"),
        (429, error("rate limited"), None),
        (400, error(7), None),
        (400, b'{"type":"other"}', None),
        (400, b"no json", None),
        (200, error("not included in your plan"), None),
    ],
)
def test_a_refusal_of_the_model(status: int, body: bytes, refusal: str | None) -> None:
    assert WIRE.refusal_of(status, body) == refusal


def test_the_refusal_check_is_the_guest_gateways_own() -> None:
    from agent_guest import gateway  # noqa: PLC0415

    for part in gateway.MODEL_REFUSALS:
        assert WIRE.refusal_of(400, error(f"x {part.upper()} y")) == gateway.MODEL_NOT_IN_PLAN


def test_the_windows_an_answer_carries() -> None:
    headers = {
        "Anthropic-Ratelimit-Unified-5h-Utilization": "0.42",
        "anthropic-ratelimit-unified-5h-reset": "1797076800",
        "anthropic-ratelimit-unified-7d-utilization": "1.5",
    }
    assert WIRE.windows(headers, NOW) == [
        {"window": "five_hour", "used_percent": 42.0, "resets_at": "2026-12-12T12:00:00.000Z", "severity": None},
        {"window": "seven_day", "used_percent": 150.0, "resets_at": None, "severity": None},
    ]


@pytest.mark.parametrize("value", ["x", "-0.1", "11", "nan"])
def test_a_window_out_of_form_is_left_out(value: str) -> None:
    assert WIRE.windows({"anthropic-ratelimit-unified-5h-utilization": value}, NOW) == []


@pytest.mark.parametrize("reset", ["soon", "1234567890123", " ", "999999999999", "253402300800"])
# the last two: twelve digits and the first second after 9999-12-31, past the calendar (a crash before the review)
def test_a_reset_out_of_form_is_no_time(reset: str) -> None:
    found = WIRE.windows(
        {"anthropic-ratelimit-unified-5h-utilization": "0.1", "anthropic-ratelimit-unified-5h-reset": reset}, NOW
    )
    assert found[0]["resets_at"] is None


def test_an_answer_without_windows() -> None:
    assert WIRE.windows({"content-type": "application/json"}, NOW) == []


def test_the_error_shape_of_the_wire() -> None:
    assert json.loads(WIRE.error(401, "authentication_error", "no")) == {
        "type": "error",
        "error": {"type": "authentication_error", "message": "no"},
    }


def test_the_families_of_this_release() -> None:
    # ADR-1027 enters `openai` and `google` (tests/platform/runner/relay/test_program_families.py)
    assert set(families.FAMILIES) == {"claude", "openrouter", "openai", "google"}
    claude, openrouter = families.FAMILIES["claude"], families.FAMILIES["openrouter"]
    assert claude.wire is WIRE
    assert openrouter.wire is WIRE
    assert {kind: item.credential_kind for kind, item in claude.kinds.items()} == {
        "subscription": "claude_subscription",
        "api_key": "anthropic_api_key",
    }
    assert {kind: item.credential_kind for kind, item in openrouter.kinds.items()} == {"platform": "platform_model_key"}
    assert families.injection("claude", "platform") is None
    assert families.injection("nope", "api_key") is None
    assert families.injection("openrouter", "platform") is openrouter.kinds["platform"]


def test_a_further_family_plugs_in_without_a_change_of_the_relay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(families, "FAMILIES", dict(families.FAMILIES))
    added = families.Family(
        "other", WIRE, {"api_key": families.Injection("other_api_key", "MODEL_UPSTREAM_OTHER", families.bearer)}
    )
    families.register(added)
    assert families.injection("other", "api_key") is added.kinds["api_key"]
    with pytest.raises(ValueError, match="exists"):
        families.register(added)
    unknown = families.Family("third", wires.AnthropicMessages(name="no-such-wire"), {})
    with pytest.raises(ValueError, match="unknown"):
        families.register(unknown)


def test_the_subscription_injection() -> None:
    incoming = [
        ("Authorization", "Bearer grant-token"),
        ("x-api-key", "session-key"),
        ("X-Goog-Api-Key", "k"),
        ("Cookie", "a=b"),
        ("Host", "relay"),
        ("Content-Length", "9"),
        ("Connection", "close, x-hop"),
        ("X-Hop", "1"),
        ("anthropic-beta", "a, b"),
        ("anthropic-version", "2023-06-01"),
        ("X-Bad", "line\r\nbreak"),
    ]
    inject = families.FAMILIES["claude"].kinds["subscription"]
    out = families.upstream_headers(incoming, inject, families.Secret("TOKENMARKER"))
    assert out == [
        ("anthropic-version", "2023-06-01"),
        ("anthropic-beta", "a,b,oauth-2025-04-20"),
        ("authorization", "Bearer TOKENMARKER"),
    ]


def test_the_api_key_and_platform_injections() -> None:
    api = families.FAMILIES["claude"].kinds["api_key"]
    assert families.upstream_headers([("anthropic-beta", "oauth-2025-04-20")], api, families.Secret("K")) == [
        ("anthropic-beta", "oauth-2025-04-20"),
        ("x-api-key", "K"),
    ]
    platform = families.FAMILIES["openrouter"].kinds["platform"]
    assert families.upstream_headers([], platform, families.Secret("P")) == [("authorization", "Bearer P")]


def test_a_secret_never_shows() -> None:
    assert "MARKER" not in repr(families.Secret("MARKER", {"owner_id": "x"}))
