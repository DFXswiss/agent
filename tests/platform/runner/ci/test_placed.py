"""The sealed parts and the download link of a CI check the hub placed on another device (ML-20,
`agent_runner.ci.placed`; 04-crypto.md section 4.11e)."""

from __future__ import annotations

import pytest

from agent_runner.ci import placed

WG = "0193000c-0000-7000-8000-0000000000c2"
OTHER_WG = "0193000c-0000-7000-8000-0000000000c3"
KEY = bytes(range(32, 64))
CHECK_KEY = "example-org/example-repo#7@" + "a" * 40 + "/unit"
OWNER = {"org_id": "o", "wg_id": WG, "task_id": "t", "session_id": "s"}


def order(**changes: object) -> dict[str, object]:
    ticket = placed.ticket_of(CHECK_KEY)
    body: dict[str, object] = {"key": CHECK_KEY, "owner": OWNER, "url": "https://codeload.github.com/x"}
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
    # a result never opens as an order, nor for another placement
    result = placed.seal(KEY, 3, {"state": "passed"}, kind=placed.RESULT, wg_id=WG, ref="p")
    assert placed.open_(KEY, result, kind=placed.RESULT, wg_id=WG, ref="p") == {"state": "passed"}
    with pytest.raises(placed.SealError):
        placed.open_(KEY, result, kind=placed.RESULT, wg_id=WG, ref="q")
    with pytest.raises(placed.SealError):
        placed.open_(KEY, result, kind=placed.ORDER, wg_id=WG, ref="p")


def test_the_sealed_text_is_what_the_hub_takes() -> None:
    """base64url without padding (the routes' pattern), and the ticket is the key's digest, never the key."""
    found = order()
    assert set(str(found["order_sealed"])) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert len(str(found["ticket"])) == 32
    assert "example" not in str(found["ticket"])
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
