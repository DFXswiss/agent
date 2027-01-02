"""When a rotation another client made settles a loss of eligibility for the credential key (ADR-5858 section 4): the
times of 2027-01-01, and the cases in which the check stays owed."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_platform import credkey
from agent_platform.batch import make_wrap
from agent_platform.credkey import Loss, OwnKey
from agent_runner.crypto.encoding import b64u_decode, format_time
from agent_runner.crypto.log.wraps import WrapSlot

from .confirming import ROTATE, owe_a_rotation
from .conftest import Tool
from .hubfake import HubFake, User
from .teams import private_org


def browser_rotates(hub: HubFake, user: User, at: datetime, *devices: str) -> None:
    """Another client of the user makes the next epoch at the hub's time `at`, for the user and `devices`."""
    epoch, key = user.cred_epoch + 1, secrets.token_bytes(32)
    principals = hub.orgs[private_org(hub, user)].log.state.principals
    kems = {user.id: user.identity.public()["kem"], **{device: principals[device].kem for device in devices}}
    for recipient, kem in kems.items():
        slot = WrapSlot("cred", user.id, epoch, recipient)
        wrap = make_wrap(user.identity, slot, b64u_decode(kem, 32), key)
        hub.wraps.append({**wrap, "wrapped_by": user.id, "created_at": format_time(at)})
    user.cred_epoch = epoch


def clock(monkeypatch: pytest.MonkeyPatch, ahead: timedelta) -> None:
    """The check runs `ahead` of the present."""

    class Later(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return datetime.now(tz) + ahead

    monkeypatch.setattr(credkey, "datetime", Later)


def attempts(hub: HubFake) -> int:
    return sum((request.method, request.path) == ROTATE for request in hub.requests)


def test_the_rotations_of_another_client_settle_the_loss_of_2027_01_01(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loss at T, rotations of the browser at T+25 s and T+84 s, then commands for nine hours: none rotates."""
    _wg, _device, lost = owe_a_rotation(tool, hub, account)
    browser_rotates(hub, account, lost + timedelta(seconds=25))
    browser_rotates(hub, account, lost + timedelta(seconds=84))
    hub.hooks[ROTATE] = lambda body, request: (403, {"error": "forbidden"})
    for minutes in (2, 10, 60, 300, 540):
        clock(monkeypatch, timedelta(minutes=minutes))
        code, answer = tool.run("status")
        assert (code, attempts(hub)) == (0, 0), (minutes, answer.get("refused"))
    assert account.cred_epoch == 3


def test_a_lost_device_the_other_client_still_wrapped_for_is_rotated_away(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The browser rotated without knowing of the loss: the device holds the newest epoch, so this tool rotates."""
    _wg, device, lost = owe_a_rotation(tool, hub, account)
    browser_rotates(hub, account, lost + timedelta(seconds=25), device)
    clock(monkeypatch, timedelta(hours=1))
    code, answer = tool.run("status")
    assert (code, answer["upkeep"]["credentials"]["status"]) == (0, "rotated")
    newest = [wrap for wrap in hub.wraps if (wrap["scope"], wrap["epoch"]) == ("cred", 3)]
    assert account.cred_epoch == 3
    assert [wrap["recipient_id"] for wrap in newest] == [account.id]


START = datetime(2027, 1, 1, 12, tzinfo=UTC)
NOW = START + timedelta(hours=1)


def owed(
    at: timedelta,
    holders: tuple[int, list[str]] | None,
    *,
    start: datetime | None = START,
    now: datetime = NOW,
) -> bool:
    """Whether the loss of device `d` at `START + at` is owed for epoch 3."""
    latest = OwnKey(3, b"", start)
    left = credkey.unsettled([{"d": Loss(START + at, "d at")}], latest, holders, now)
    return credkey.rotation_owed([loss for found in left for loss in found.values()], start, now)


@pytest.mark.parametrize("seconds", [-299, -84, 0, 300])
def test_within_the_margin_the_holders_decide(seconds: int) -> None:
    at = timedelta(seconds=seconds)
    assert owed(at, (3, [])) is False
    assert owed(at, (3, ["other"])) is False
    assert owed(at, (3, ["other", "d"])) is True


@pytest.mark.parametrize(
    "holders",
    [None, (2, []), (4, []), (3, [str(number) for number in range(credkey.HOLDERS_MAX)])],
    ids=["unknown", "older epoch", "newer epoch", "cut"],
)
def test_holders_that_prove_nothing_leave_the_loss_owed(holders: tuple[int, list[str]] | None) -> None:
    assert owed(timedelta(seconds=-84), holders) is True


def test_an_unknown_or_future_start_leaves_the_loss_owed() -> None:
    assert owed(timedelta(seconds=-84), (3, []), start=None) is True
    assert owed(timedelta(seconds=-84), (3, []), now=START - timedelta(seconds=301)) is True


def test_a_loss_after_the_margin_is_owed_whatever_the_holders_say() -> None:
    assert owed(timedelta(seconds=301), (3, ["d"])) is True
    assert owed(timedelta(seconds=301), (3, [])) is True


def test_a_loss_clearly_before_the_start_stays_settled() -> None:
    """The rule before the holders counted: a holder the logs do not entitle is a loss of its own (`holder_losses`)."""
    assert owed(timedelta(seconds=-301), (3, ["d"])) is False
