"""The prompt cache measurement of a session of every subscription kind (guest change CACHE-LIFETIME, KONZEPT E-100):
the gateway of each agent program records the same fields by the same rule (``gateway.Gateway.measured``)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_guest.control import ControlContext
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID, ControlClient
from tests.platform.guest.gateway.conftest import (
    OPUS,
    PROGRAM_ROUTE,
    Api,
    credential_body,
    journal_bodies,
    messages,
    responses_body,
    text_step,
)
from tests.platform.kind_cases import each_kind

SERVED_A = "01a269d0-0000-7000-8000-0000000000a1"
SERVED_B = "01a269d0-0000-7000-8000-0000000000b2"
GUEST_SIDE: dict[str, tuple[str, str, Callable[[str], dict[str, Any]], str]] = {
    "claude_subscription": ("subscription", "/model/v1/messages?beta=true", messages, OPUS),
    "openai_subscription": ("openai_subscription", PROGRAM_ROUTE, responses_body, "gpt-5.2-codex"),
}
"""Per kind: its provisioning (``credential_body``), its program's route, a request of a model, and the model."""


def usage_of(context: ControlContext, count: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + 10
    while len(found := [body for _session, body in journal_bodies(context, "usage")]) < count:
        assert time.monotonic() < deadline, f"expected {count} usage records, found {found}"
        time.sleep(0.02)
    return found


@pytest.fixture
def provider(request: pytest.FixtureRequest) -> Callable[[str], str]:
    """Start the provider of a kind, with the session on the kind's program; the URL."""

    def start(subscription_kind: str) -> str:
        provisioning = GUEST_SIDE[subscription_kind][0]
        if provisioning == subscription_kind:  # the further program's: its route takes only a session that runs it
            request.getfixturevalue("second_program")
            return str(request.getfixturevalue("responses_upstream")(provisioning).url)
        steps = [text_step(text) for text in ("One.", "Two.", "Three.", "Four.", "Five.")]
        return str(request.getfixturevalue("start_double")(provisioning, *steps).url)

    return start


@each_kind()
def test_every_program_measures_its_accepted_requests_alike(
    *,
    subscription_kind: str,
    provider: Callable[[str], str],
    control_client: ControlClient,
    session: Session,
    api: Api,
    context: ControlContext,
) -> None:
    """A request the gateway answers itself (a model off the allow-list) carries no field and is no previous request;
    the first accepted one of each model has nothing to compare with; the next ones name the time since the one before
    of their model and whether another subscription record served it. None of these bodies asks for a cache
    lifetime."""
    provisioning, route, request_of, model = GUEST_SIDE[subscription_kind]
    side = f"{model}-side"
    url = provider(subscription_kind)

    def put(record: str) -> None:
        allowed = credential_body(provisioning, url, models={model: 400_000, side: 400_000})
        body = allowed | {"subscription_id": record}
        reply = control_client.request("PUT", f"/v1/sessions/{SESSION_ID}/credential", body)
        assert (reply.status, reply.json()) == (200, {}), reply.body

    put(SERVED_A)
    assert api.request("POST", route, request_of("not-allowed")).status == 400
    sent = ((SERVED_A, model), (SERVED_A, side), (SERVED_A, model), (SERVED_B, model), (SERVED_B, side))
    for count, (record, asked) in enumerate(sent, start=2):
        put(record)
        assert api.request("POST", route, request_of(asked)).status == 200
        usage_of(context, count)  # the record is written once the answer ended
    measured = ("model", "cache_ttl", "gap", "subscription_changed")
    assert [[usage.get(name) for name in measured] for usage in usage_of(context, 6)] == [
        ["not-allowed", None, None, None],
        [model, "none", "first", None],
        [side, "none", "first", None],
        [model, "none", "lt5m", False],
        [model, "none", "lt5m", True],
        [side, "none", "lt5m", True],
    ]
