"""U-HUB-device: the device's own name a runner sends with `Agent-Host-Name` (agent_hub.device.host_name, ADR-3033):
parsing of the header value and recording on connect - kept for a platform device, dropped for an organization's own
device, kept without a header or with a malformed one, replaced by a new one - and the class it never touches."""

from __future__ import annotations

import psycopg
import pytest

from agent_hub.device import host_name
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.kept import history


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("runner-07", "runner-07"),
        ("%20runner-07%20", "runner-07"),
        ("r%C3%A9seau-07", "r\u00e9seau-07"),
        ("x" * 100, "x" * 100),
        (None, None),
        ("", None),
        ("%20%20", None),
        ("localhost", None),
        ("LocalHost", None),
        ("runner-07.example.org", None),  # one label only
        ("runner%2007", None),  # no white space
        ("runner%0A07", None),
        ("zero%E2%80%8Bwidth", None),  # a format character
        ("%FF", None),  # not UTF-8
        ("r\u00e9seau", None),  # not ASCII on the wire
        ("x" * 101, None),
    ],
)
def test_parse_host(value: str | None, expected: str | None) -> None:
    assert host_name.HEADER == "agent-host-name"
    assert host_name.parse_host(value) == expected


def test_a_platform_device_keeps_its_newest_host_name(hub: HubHarness) -> None:
    key = hub.keys.device()
    device = key.principal.principal_id
    assert device is not None
    with hub.pool.connection() as connection:

        def stored() -> tuple[object, object, object]:
            row = connection.execute(
                "SELECT host_name, name_hint, vm_class FROM hub.device WHERE id = %s", (device,)
            ).fetchone()
            assert row is not None
            return row[0], row[1], row[2]

        assert stored() == (None, "Mac mini M6", "M6")
        presence.connect(connection, device, "a", hub.clock(), 30, host="runner-07")
        assert stored() == ("runner-07", "Mac mini M6", "M6")
        # a connection without the header, or with a malformed one (parsed to None by the route), keeps it
        presence.connect(connection, device, "a", hub.clock(), 30)
        presence.connect(connection, device, "a", hub.clock(), 30, host=host_name.parse_host("bad.example"))
        assert stored() == ("runner-07", "Mac mini M6", "M6")
        # the same value writes nothing; a new one replaces it; the hardware name and the class stay
        host_name.record_host(connection, device, "runner-07")
        host_name.record_host(connection, device, "runner-08")
        assert stored() == ("runner-08", "Mac mini M6", "M6")
    # rule E-66: every replaced host name is kept in row_history (by the device), the unchanged write left no row
    names = [row[2]["host_name"] for row in history(hub.pool, "device") if "host_name" in row[2]]
    assert names == [None, "runner-07"]


def test_an_organization_s_own_device_never_stores_its_host_name(hub: HubHarness) -> None:
    """A private computer's host name may hold a person's name: the hub drops it (ADR-3033)."""
    key = hub.keys.device(kind="org")
    device = key.principal.principal_id
    assert device is not None
    with hub.pool.connection() as connection:
        presence.connect(connection, device, "a", hub.clock(), 30, host="runner-07")
        host_name.record_host(connection, device, "runner-08")
        row = connection.execute("SELECT host_name FROM hub.device WHERE id = %s", (device,)).fetchone()
    assert row == (None,)
    assert not [row for row in history(hub.pool, "device") if "host_name" in row[2]]


def test_the_database_refuses_a_host_name_the_hub_would_drop(hub: HubHarness) -> None:
    """The checks of migration 20261226212419_device_host_name hold also against a direct write: no host name for an
    organization's own device (`device_host_name_platform`), and for a platform device one label without a dot,
    white space or `localhost` (`device_host_name_check`); a valid name is kept."""
    own = hub.keys.device(kind="org").principal.principal_id
    platform = hub.keys.device().principal.principal_id
    assert own is not None
    assert platform is not None
    update = "UPDATE hub.device SET host_name = %s WHERE id = %s"
    with hub.pool.connection() as connection:
        refused = [("runner-07", own), ("runner-07.example", platform), ("runner 07", platform)]
        refused += [("localhost", platform), ("LocalHost", platform)]
        for value, device in refused:
            with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
                connection.execute(update, (value, device))
        connection.execute(update, ("runner-07", platform))
        stored = [
            connection.execute("SELECT host_name FROM hub.device WHERE id = %s", (device,)).fetchone()
            for device in (own, platform)
        ]
    assert stored == [(None,), ("runner-07",)]
