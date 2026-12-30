"""The sealed parts and the download link of a CI check the hub placed on another device (ML-20,
`agent_runner.ci.placed`; 04-crypto.md section 4.11e)."""

from __future__ import annotations

import asyncio

import pytest

from agent_runner.ci import placed
from agent_runner.sync.http import HubRefusal, HubTransportError

WG = "0193000c-0000-7000-8000-0000000000c2"
OTHER_WG = "0193000c-0000-7000-8000-0000000000c3"
KEY = bytes(range(32, 64))
CHECK_KEY = "example-org/example-repo#7@" + "a" * 40 + "/unit"
OWNER = {"org_id": "o", "wg_id": WG, "task_id": "t", "session_id": "s"}
NONCE = "1e" * 16
"""The run nonce of the source's record of the check (`agent_runner.ci.area.Check.nonce`)."""


def order(**changes: object) -> dict[str, object]:
    ticket = placed.ticket_of(CHECK_KEY, NONCE)
    body: dict[str, object] = {"key": CHECK_KEY, "nonce": NONCE, "owner": OWNER, "url": "https://codeload.github.com/x"}
    body.update(changes)
    return {
        "id": "p",
        "wg_id": WG,
        "epoch": 3,
        "ticket": ticket,
        "order_sealed": placed.seal(KEY, 3, body, kind=placed.ORDER, wg_id=WG, ref=ticket),
    }


def test_an_order_opens_only_for_its_workgroup_ticket_and_kind() -> None:
    found = order()
    assert placed.epoch_of(str(found["order_sealed"])) == 3
    assert placed.open_order(KEY, found)["key"] == CHECK_KEY
    for changed in ({"wg_id": OTHER_WG}, {"ticket": "0" * 32}):
        with pytest.raises(placed.SealError):
            placed.open_order(KEY, {**found, **changed})
    with pytest.raises(placed.SealError):
        placed.open_order(bytes(32), found)
    # an order of another check (its key gives another ticket) or another workgroup's owner is refused
    with pytest.raises(placed.SealError):
        placed.open_order(
            KEY, order(key="example-org/example-repo#8@" + "b" * 40 + "/unit") | {"ticket": found["ticket"]}
        )
    with pytest.raises(placed.SealError):
        placed.open_order(KEY, order(owner={**OWNER, "wg_id": OTHER_WG}))
    # an order of another run of the same check (its nonce gives another ticket) is refused as well
    with pytest.raises(placed.SealError):
        placed.open_order(KEY, order(nonce="2f" * 16) | {"ticket": found["ticket"]})
    # a result never opens as an order, nor for another placement
    result = placed.seal(KEY, 3, {"state": "passed"}, kind=placed.RESULT, wg_id=WG, ref="p")
    assert placed.open_(KEY, result, kind=placed.RESULT, wg_id=WG, ref="p") == {"state": "passed"}
    with pytest.raises(placed.SealError):
        placed.open_(KEY, result, kind=placed.RESULT, wg_id=WG, ref="q")
    with pytest.raises(placed.SealError):
        placed.open_(KEY, result, kind=placed.ORDER, wg_id=WG, ref="p")


def test_the_sealed_text_is_what_the_hub_takes() -> None:
    """base64url without padding (the routes' pattern), and the ticket is the digest of the key and the run nonce,
    never the key; another run of the same key gets another ticket (Review 2 defect 2)."""
    found = order()
    assert set(str(found["order_sealed"])) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert len(str(found["ticket"])) == 32
    assert "example" not in str(found["ticket"])
    assert placed.ticket_of(CHECK_KEY, NONCE) != placed.ticket_of(CHECK_KEY, "2f" * 16)
    with pytest.raises(placed.SealError):
        placed.epoch_of("not sealed")


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://codeload.github.com/example-org/example-repo/legacy.tar.gz/abc?token=x", True),
        ("http://codeload.github.com/example-org/example-repo/legacy.tar.gz/abc", False),
        ("https://user:pw@codeload.github.com/x", False),
        ("https://example.com/x", False),
        ("https://codeload.github.com.example.com/x", False),
        ("https://codeload.github.com/" + "x" * placed.URL_MAX, False),
        (None, False),
    ],
)
def test_a_target_downloads_only_from_github_s_archive_host(url: object, ok: bool) -> None:
    assert placed.allowed(url) is ok


class _Hub:
    """The source's hub client: each request answered by the next of `answers` (an exception is raised)."""

    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, object]] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        assert method == "POST"
        self.calls.append((target, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, dict)
        return answer


async def _key(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    del wg_id, epoch
    return 3, KEY


async def _no_key(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    del wg_id, epoch
    return None


def _place(hub: _Hub, keys: placed.Keys = _key) -> dict[str, object] | None:
    placer = placed.Placer(hub, keys, lambda _line: None)
    return asyncio.run(placer.place(WG, "s", CHECK_KEY, 2, {"key": CHECK_KEY, "nonce": NONCE, "owner": OWNER}))


def test_place_says_it_does_not_know_when_the_answer_was_lost() -> None:
    """Defect 7 of Review 1: a transport error or a server error may hide a placement the hub made, so `place` answers
    None (ask again with the same ticket), never `no_room`; a refusal of the hub is a definite no."""
    assert _place(_Hub(HubTransportError("hub_unreachable"))) is None
    assert _place(_Hub(HubRefusal(503, "unavailable"))) is None
    assert _place(_Hub(HubRefusal(403, "forbidden"))) == {"state": placed.NO_ROOM}
    answer = {"id": "p", "state": "placed", "reason": None, "target_id": "t", "result_sealed": None}
    hub = _Hub(dict(answer), dict(answer))
    assert _place(hub) == answer
    assert _place(hub) == answer
    # the same run of the check asks with the same ticket every time, so the hub answers the row it already made
    [(first_target, first), (second_target, second)] = hub.calls
    assert first_target == second_target == placed.BASE
    assert isinstance(first, dict)
    assert isinstance(second, dict)
    assert first["ticket"] == second["ticket"] == placed.ticket_of(CHECK_KEY, NONCE)
    # without a key of the workgroup nothing is asked: the check stays on its device
    quiet = _Hub()
    assert _place(quiet, _no_key) == {"state": placed.NO_ROOM}
    assert quiet.calls == []


def test_a_ticket_is_settled_without_a_key_and_an_unclear_answer_says_so() -> None:
    """The question names the ticket of the request and nothing sealed. A lost answer (None) and a hub that refuses the
    question (empty) say nothing about the check."""
    row = {"id": "p", "state": "ended", "reason": "cancelled", "target_id": None, "result_sealed": None}
    hub = _Hub(HubTransportError("hub_unreachable"), HubRefusal(503, "unavailable"), HubRefusal(400, "x"), dict(row))
    placer = placed.Placer(hub, _no_key, lambda _line: None)

    async def asked() -> list[object]:
        return [await placer.withdraw("s", CHECK_KEY, NONCE, 2, "stopped") for _ in range(4)]

    assert asyncio.run(asked()) == [None, None, {}, row]
    body = {"ticket": placed.ticket_of(CHECK_KEY, NONCE), "session_id": "s", "cpus": 2, "reason": "stopped"}
    assert hub.calls == [(placed.CANCEL, body)] * 4


def test_the_other_requests_answer_as_the_hub_had_said_no_when_it_is_not_reached() -> None:
    lost = HubTransportError("hub_unreachable")
    placer = placed.Placer(_Hub(lost, lost, lost, HubRefusal(404, "not_found")), _key, lambda _line: None)

    async def asked() -> tuple[object, ...]:
        return (
            await placer.room("s", 2),
            await placer.poll("p"),
            await placer.cancel("p", "closed"),
            await placer.cancel("p", "closed"),
        )

    assert asyncio.run(asked()) == (False, None, False, False)


def test_poll_answers_only_the_placement_it_asked_for() -> None:
    placer = placed.Placer(
        _Hub({"placements": [{"id": "q", "state": "placed"}, {"id": "p", "state": "running"}]}, {"placements": "x"}),
        _key,
        lambda _line: None,
    )

    async def asked() -> tuple[object, ...]:
        return await placer.poll("p"), await placer.poll("p")

    assert asyncio.run(asked()) == ({"id": "p", "state": "running"}, None)


def test_a_result_opens_only_for_its_placement_with_the_key_of_its_epoch() -> None:
    sealed = placed.seal(KEY, 3, {"state": "passed"}, kind=placed.RESULT, wg_id=WG, ref="p")
    placer = placed.Placer(_Hub(), _key, lambda _line: None)
    assert asyncio.run(placer.result(WG, "p", sealed)) == {"state": "passed"}
    assert asyncio.run(placer.result(WG, "q", sealed)) is None
    assert asyncio.run(placer.result(WG, "p", "not sealed")) is None
    assert asyncio.run(placed.Placer(_Hub(), _no_key, lambda _line: None).result(WG, "p", sealed)) is None
    listed = placed.seal(KEY, 3, ["passed"], kind=placed.RESULT, wg_id=WG, ref="p")
    assert asyncio.run(placer.result(WG, "p", listed)) is None
