"""U-HUB-device: the hardware name a runner proposes with `Agent-Device-Name` (agent_hub.device.name_hint): parsing
of the header value and recording on connect (kept without a header, replaced by a new one)."""

from __future__ import annotations

from agent_hub.device import name_hint
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.kept import history


def test_parse_name() -> None:
    assert name_hint.parse_name("Mac%20Studio%20M5%20Ultra") == "Mac Studio M5 Ultra"
    assert name_hint.parse_name("%20B%C3%BCro%20Rechner%20") == "Büro Rechner"
    assert name_hint.parse_name("MacBook Pro M4 Max") == "MacBook Pro M4 Max"
    for bad in (
        None,
        "",
        "%20%20",
        "%FF",  # not UTF-8
        "two%0Alines",
        "zero%E2%80%8Bwidth",  # a format character
        "Büro",  # not ASCII on the wire
        "x" * 101,
        "%41" * (name_hint.ENCODED_MAX // 3 + 1),
    ):
        assert name_hint.parse_name(bad) is None, bad
    assert name_hint.parse_name("x" * 100) == "x" * 100


def test_record_name(hub: HubHarness) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    with hub.pool.connection() as connection:

        def stored() -> object:
            row = connection.execute("SELECT name_hint FROM hub.device WHERE id = %s", (device,)).fetchone()
            assert row is not None
            return row[0]

        assert presence.connect(connection, device, "a", hub.clock(), 30, name="Mac mini M4") is False
        assert stored() == "Mac mini M4"
        presence.connect(connection, device, "a", hub.clock(), 30)
        assert stored() == "Mac mini M4"
        name_hint.record_name(connection, device, "Mac mini M4 Pro")
        assert stored() == "Mac mini M4 Pro"
    # rule E-66: every replaced name is kept in row_history (by the device)
    # (the test device was inserted as a Mac mini M6 that had reported its hardware, `HubHarness.keys`)
    names = [row[2]["name_hint"] for row in history(hub.pool, "device") if "name_hint" in row[2]]
    assert names == ["Mac mini M6", "Mac mini M4"]
    assert {row[4] for row in history(hub.pool, "device")} == {str(device)}


def test_the_first_hardware_name_decides_the_class_once(hub: HubHarness) -> None:
    """ADR-1085 D15 (Review 1): the class is the operator's, not the device's. A new device (no hardware name, no
    class yet: enrolment carries no name) gets the class of the chip of the first name it reports and keeps it; a later
    name - another chip, a host name - never changes it. A first name without a chip of a class leaves it without a
    class (no new VM) until an operator sets one, and a later name does not give it one either."""
    key, other = hub.keys.device(), hub.keys.device()
    device, second = key.principal.principal_id, other.principal.principal_id
    assert device is not None
    assert second is not None
    with hub.pool.connection() as connection:

        def stored(which: object) -> tuple[object, object]:
            row = connection.execute("SELECT vm_class, name_hint FROM hub.device WHERE id = %s", (which,)).fetchone()
            assert row is not None
            return row[0], row[1]

        connection.execute(
            "UPDATE hub.device SET vm_class = NULL, name_hint = NULL WHERE id = ANY(%s::uuid[])", ([device, second],)
        )
        presence.connect(connection, device, "a", hub.clock(), 30, name="Mac Studio M5 Ultra")
        assert stored(device) == ("M5", "Mac Studio M5 Ultra")
        for later in ("Mac mini M6", "build-host", "MacBook Pro M4 Max"):
            name_hint.record_name(connection, device, later)
            assert stored(device) == ("M5", later)  # a changed name changes nothing of the class
        name_hint.record_name(connection, second, "build-host")
        assert stored(second) == (None, "build-host")
        name_hint.record_name(connection, second, "Mac mini M6")
        assert stored(second) == (None, "Mac mini M6")  # only the first name decides
        # the operator's class stays whatever the device reports
        connection.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", (device,))
        name_hint.record_name(connection, device, "Mac Studio M5 Ultra")
        assert stored(device) == ("M6", "Mac Studio M5 Ultra")
