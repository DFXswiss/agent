"""U-HUB-device (ADR-074): the path of `agent-platform device add --this-computer` - the person creates the device
invitation, the computer enrolls with it as an org device - writes the row of `hub.device_enrollment`, which names the
invitation and so the person who added the device; hub migration 0062 adds it for the org devices enrolled before.
Before, only a platform enrollment wrote it, and every check that reads it found nothing."""

from __future__ import annotations

from agent_hub.db.migrate import default_directory
from tests.platform.hub.device.support import Fleet, new_device
from tests.platform.hub.orgs.support import World, new_id


def _added(fleet: Fleet, world: World) -> tuple[str, str, str]:
    draft = world.public_org()
    wg = new_id()
    draft.add("wg_create", draft.founder, wg=wg, epoch=1)
    assert draft.post(draft.founder, draft.wraps(draft.founder, "wg", wg, 1, [draft.founder])).status_code == 200
    found = fleet.org_invite(draft, {wg: "device"})
    device = new_device()
    response = fleet.enroll_org(draft, device, found)
    assert response.status_code == 200, response.text
    return device.id, found.invite_id, draft.founder.id


def _rows(fleet: Fleet, device: str) -> list[tuple[object, ...]]:
    return fleet.rows(
        "SELECT e.invite_id, e.request->>'kind', e.request->>'os', e.certified_at IS NOT NULL, i.created_by::text"
        " FROM hub.device_enrollment e JOIN hub.invite i ON i.id = e.invite_id WHERE e.device_id = %s",
        device,
    )


def test_an_org_enrollment_writes_its_row(fleet: Fleet, world: World) -> None:
    device, invite, founder = _added(fleet, world)
    assert _rows(fleet, device) == [(invite, "org", "linux", True, founder)]
    # certified at once: an org device never reaches the platform's certification list
    assert fleet.rows("SELECT count(*) FROM hub.device_enrollment WHERE certified_at IS NULL") == [(0,)]


def test_the_migration_adds_the_row_of_a_device_enrolled_before(fleet: Fleet, world: World) -> None:
    device, invite, founder = _added(fleet, world)
    fleet.execute("DELETE FROM hub.device_enrollment WHERE device_id = %s", device)  # as the older hub left it
    assert _rows(fleet, device) == []
    text = default_directory().joinpath("0062_org_device_enrollment.sql").read_text(encoding="utf-8")
    fleet.execute(text)
    fleet.execute(text)  # a second run changes nothing
    assert _rows(fleet, device) == [(invite, "org", "linux", True, founder)]
    assert fleet.rows("SELECT created_at = certified_at FROM hub.device_enrollment WHERE device_id = %s", device) == [
        (True,)
    ]
