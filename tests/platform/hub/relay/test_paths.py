"""Which way a stream goes (`agent_hub.relay.paths`), alone and on the real hub with two device sockets."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import HubSigner
from agent_hub.relay import paths, ticket

PRIVATE = Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
ORIGIN = "wss://relay.example.test"
SOURCE = UUID("0193002d-0000-7000-8000-0000000000a1")
TARGET = UUID("0193002d-0000-7000-8000-0000000000b1")
PLACEMENT = UUID("0193002d-0000-7000-8000-0000000000d1")


class Clock:
    now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def made() -> tuple[paths.Paths, Clock]:
    clock = Clock()
    return paths.Paths(ORIGIN, HubSigner("hub-test", PRIVATE).sign, clock=clock), clock


def test_an_end_goes_through_the_relay_only_when_the_other_device_knows_it() -> None:
    way, _ = made()
    assert way.relayed(PLACEMENT, "calls", peer=True)
    assert not way.relayed(PLACEMENT, "calls", peer=False)
    assert not way.relayed(PLACEMENT, "calls", peer=None)


def test_a_choice_holds_while_the_other_device_is_away_and_until_it_ends() -> None:
    way, clock = made()
    way.frame(SOURCE, PLACEMENT, "calls", "source")
    assert way.relayed(PLACEMENT, "calls", peer=None)
    assert not way.relayed(PLACEMENT, "workspace", peer=None)
    clock.now += ticket.RUN_SECONDS
    assert not way.relayed(PLACEMENT, "calls", peer=None)
    way.frame(SOURCE, PLACEMENT, "calls", "source")
    assert not way.ended(TARGET, PLACEMENT, "calls")  # only the source of the stream says so
    assert way.ended(SOURCE, PLACEMENT, "calls")
    assert not way.ended(SOURCE, PLACEMENT, "calls")
    assert not way.relayed(PLACEMENT, "calls", peer=None)


def test_a_device_that_came_back_with_an_older_runner_ends_the_choice() -> None:
    way, _ = made()
    way.frame(SOURCE, PLACEMENT, "calls", "source")
    assert not way.relayed(PLACEMENT, "calls", peer=False)
    assert not way.relayed(PLACEMENT, "calls", peer=None)


def test_the_frame_holds_the_ticket_of_exactly_this_end_and_the_pair_is_told_once() -> None:
    way, clock = made()
    text, joined = way.frame(SOURCE, PLACEMENT, "calls", "source")
    frame = json.loads(text)
    found = ticket.check(frame.pop("ticket"), key=PRIVATE.public_key(), relay=ORIGIN, now=clock.now)
    assert (found.device, found.placement, found.phase, found.role) == (str(SOURCE), str(PLACEMENT), "calls", "source")
    assert frame == {
        "type": "run.relay",
        "placement": str(PLACEMENT),
        "phase": "calls",
        "role": "source",
        "url": f"{ORIGIN}/v1/relay",
    }
    again = way.frame(SOURCE, PLACEMENT, "calls", "source")[1]
    second = way.frame(TARGET, PLACEMENT, "calls", "target")[1]
    renewed = way.frame(TARGET, PLACEMENT, "calls", "target")[1]
    assert (joined, again, second, renewed) == (False, False, True, False)


GOOD = {"phase": "calls", "reason": "expired", "seconds": 3, "bytes": 4}


def test_the_end_of_a_stream_becomes_its_audit_detail() -> None:
    assert paths.ended({**GOOD, "type": "run.ended"}) == GOOD


@pytest.mark.parametrize(
    "changed", [{"reason": "flow"}, {"seconds": -1}, {"seconds": True}, {"bytes": "4"}, {"bytes": 2**53}]
)
def test_an_end_of_another_form_is_refused(changed: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="ended"):
        paths.ended({**GOOD, **changed})
