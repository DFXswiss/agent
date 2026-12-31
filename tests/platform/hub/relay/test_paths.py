"""Which way a stream goes (`agent_hub.relay.paths`), alone and on the real hub with two device sockets."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import HubSigner
from agent_hub.audit.details import detail_violation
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
    way, clock = made()
    assert way.relayed(PLACEMENT, "calls", peer=True)
    assert not way.relayed(PLACEMENT, "calls", peer=False)
    assert not way.relayed(PLACEMENT, "calls", peer=None)
    clock.now += paths.DIRECT_SECONDS
    assert way.relayed(PLACEMENT, "calls", peer=True)


def test_an_end_sent_to_the_device_sockets_keeps_its_peer_there_until_it_joined_them() -> None:
    way, _ = made()
    assert not way.relayed(PLACEMENT, "calls", peer=None)
    assert not way.relayed(PLACEMENT, "calls", peer=True)
    assert way.relayed(PLACEMENT, "workspace", peer=True)


def _open(way: paths.Paths, role: str) -> bool:
    return way.frame(SOURCE if role == "source" else TARGET, PLACEMENT, "calls", role)[1]


@pytest.mark.parametrize("first", ["source", "target"])
def test_a_stream_that_opens_again_is_told_as_a_new_one_and_the_late_end_of_the_first_too(first: str) -> None:
    way, _ = made()
    second = "target" if first == "source" else "source"
    assert [_open(way, "source"), _open(way, "target")] == [False, True]
    assert not _open(way, first)
    assert way.ended(SOURCE, PLACEMENT, "calls")  # the report of the first stream came late
    assert not way.ended(SOURCE, PLACEMENT, "calls")
    assert _open(way, second)
    assert way.ended(SOURCE, PLACEMENT, "calls")


def test_a_renewal_opens_nothing_and_is_all_a_restarted_hub_needs_for_the_end() -> None:
    way, _ = made()
    assert not way.frame(SOURCE, PLACEMENT, "calls", "source", renewing=TARGET)[1]
    assert not way.frame(TARGET, PLACEMENT, "calls", "target", renewing=SOURCE)[1]
    assert way.ended(SOURCE, PLACEMENT, "calls")


def test_the_streams_of_a_device_name_the_other_end() -> None:
    way, _ = made()
    _open(way, "source")
    assert way.peers(SOURCE) == []
    _open(way, "target")
    way.frame(TARGET, PLACEMENT, "result", "target")
    way.frame(TARGET, PLACEMENT, "result", "source")  # one device at both ends has nobody to tell
    assert way.peers(SOURCE) == [(TARGET, PLACEMENT, "calls", "target")]
    assert way.peers(TARGET) == [(SOURCE, PLACEMENT, "calls", "source")]


@pytest.mark.parametrize("role", ["source", "target"])
def test_after_a_restart_the_first_renewal_names_both_ends(role: str) -> None:
    way, _ = made()
    device, peer = (SOURCE, TARGET) if role == "source" else (TARGET, SOURCE)
    way.frame(device, PLACEMENT, "calls", role, renewing=peer)
    assert way.peers(peer) == [(device, PLACEMENT, "calls", role)]
    assert way.peers(device) == [(peer, PLACEMENT, "calls", "target" if role == "source" else "source")]


def test_after_a_restart_a_renewal_of_the_target_alone_is_enough_for_the_report_of_the_source() -> None:
    way, _ = made()
    way.frame(TARGET, PLACEMENT, "calls", "target", renewing=SOURCE)
    assert way.ended(SOURCE, PLACEMENT, "calls")
    assert not way.ended(SOURCE, PLACEMENT, "calls")


def test_after_a_restart_a_source_that_opens_before_it_renewed_begins_a_new_stream() -> None:
    way, _ = made()
    way.frame(TARGET, PLACEMENT, "calls", "target", renewing=SOURCE)
    assert not _open(way, "source")
    assert way.ended(SOURCE, PLACEMENT, "calls")  # the stream from before the restart
    assert not way.ended(SOURCE, PLACEMENT, "calls")  # of the new one only one end came
    assert _open(way, "target")
    assert way.ended(SOURCE, PLACEMENT, "calls")


def test_a_choice_holds_while_the_other_device_is_away_and_until_it_ends() -> None:
    way, clock = made()
    way.frame(SOURCE, PLACEMENT, "calls", "source")
    assert way.relayed(PLACEMENT, "calls", peer=None)
    assert not way.relayed(PLACEMENT, "workspace", peer=None)
    clock.now += paths.CHOICE_SECONDS
    assert not way.relayed(PLACEMENT, "calls", peer=None)
    clock.now += paths.DIRECT_SECONDS
    way.frame(SOURCE, PLACEMENT, "calls", "source")
    assert not way.ended(SOURCE, PLACEMENT, "calls")  # one end alone is no stream
    way.frame(TARGET, PLACEMENT, "calls", "target")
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
    renewed = way.frame(TARGET, PLACEMENT, "calls", "target", renewing=SOURCE)[1]
    assert (joined, again, second, renewed) == (False, False, True, False)


GOOD = {"phase": "calls", "reason": "expired", "seconds": 3, "bytes": 4}


@pytest.mark.parametrize("reason", sorted(paths.END_REASONS))
def test_the_end_of_a_stream_becomes_its_audit_detail(reason: str) -> None:
    good = {**GOOD, "reason": reason}
    assert paths.ended({**good, "type": "run.ended"}) == good
    assert detail_violation("run_stream.close", good) is None


@pytest.mark.parametrize(
    "changed", [{"reason": "stalled"}, {"seconds": -1}, {"seconds": True}, {"bytes": "4"}, {"bytes": 2**53}]
)
def test_an_end_of_another_form_is_refused(changed: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="ended"):
        paths.ended({**GOOD, **changed})
