"""DR-01 with the transfer jobs of ADR-1892: an item of a job moves a record between the org and one of its users, so
the org is its new owner (`to_org`) or its old one (`to_user`). An org's export and its restore select the items of
both directions of its own jobs and none of another org's (`agent_hub.backup.tables`, rule of
`subscription_transfer_item`); a rule that reads only one side of an item loses the other direction."""

from __future__ import annotations

import secrets
from uuid import UUID

from tests.platform.hub.backup.support import Estate, Json, find_row, lines, resign, rows_of
from tests.platform.hub.backup.test_restore import run
from tests.platform.hub.conftest import HubDatabase

TABLE = "subscription_transfer_item"


def _job(estate: Estate, org: str, started_by: str, *, direction: str, from_owner: str, to_owner: str) -> str:
    """A transfer job of `org` with one pending item; the ID of the item's record."""
    job, record, now = UUID(int=secrets.randbits(128)), UUID(int=secrets.randbits(128)), estate.hub.clock()
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
            " created_at, updated_at) VALUES (%s, %s, %s, %s, 'domain=example.com', 1, 0, 0, %s, %s)",
            (job, org, started_by, direction, now, now),
        )
        connection.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
            (job, record, from_owner, to_owner, now),
        )
    return str(record)


def _jobs(estate: Estate) -> dict[str, str]:
    """The record IDs of the items of four jobs: the estate's `to_org` job of its org (the writer's record to the org),
    a `to_user` job of its org (a record of the org back to the writer), and one job of each direction of the other
    org (between the stranger and the stranger's org)."""
    org, other = estate.org, estate.other_org
    writer, stranger = str(estate.scene.writer.id), str(estate.scene.stranger.id)
    return {
        "to_org": estate.org_subscription,
        "to_user": _job(estate, org, writer, direction="to_user", from_owner=org, to_owner=writer),
        "other_to_org": _job(estate, other, stranger, direction="to_org", from_owner=stranger, to_owner=other),
        "other_to_user": _job(estate, other, stranger, direction="to_user", from_owner=other, to_owner=stranger),
    }


def _records(data: bytes) -> set[str]:
    return {str(row["credential_id"]) for row in rows_of(data, TABLE)}


def test_an_orgs_export_holds_the_items_of_both_directions_of_its_jobs_and_none_of_another_org(
    estate: Estate,
) -> None:
    records = _jobs(estate)
    assert _records(estate.export()) == {records["to_org"], records["to_user"]}
    assert _records(estate.export(estate.other_org)) == {records["other_to_org"], records["other_to_user"]}


def test_an_orgs_restore_selects_the_items_of_both_directions_of_its_jobs_and_none_of_another_org(
    estate: Estate, target: HubDatabase
) -> None:
    """The restore compares the files by its own selection of each file's org (`restore._selected_by`): an item of
    the org that its file lacks while the other org's file of the same moment holds it is refused as `conflict` in
    either order, for both directions; the two unchanged files restore, so neither file's selection takes an item of
    the other org, and every item is restored."""
    records = _jobs(estate)
    own, other = estate.export(), estate.export(estate.other_org)
    template = find_row(lines(other)[:-1], TABLE)
    for direction in ("to_org", "to_user"):
        record = records[direction]
        # the item as a line of the file, from the database (not from the export, whose rule is what is tested)
        [(job, from_owner, to_owner)] = estate.rows(
            f"SELECT transfer_id::text, from_owner::text, to_owner::text FROM hub.{TABLE} WHERE credential_id = %s",
            record,
        )
        moved = dict(template, transfer_id=job, credential_id=record, from_owner=from_owner, to_owner=to_owner)

        def without(body: list[Json], record: str = record) -> None:
            body[:] = [
                item for item in body if not (item.get("table") == TABLE and item["row"]["credential_id"] == record)
            ]

        def holding(body: list[Json], moved: Json = moved) -> None:
            index = max(i for i, item in enumerate(body) if i and item["table"] == TABLE)
            body.insert(index + 1, {"table": TABLE, "row": dict(moved)})

        lacking, held = resign(own, estate.hub, without), resign(other, estate.hub, holding)
        assert record not in _records(lacking)
        assert record in _records(held)
        # the org's file selects the item it lacks, the other org's file of the same moment holds it
        assert run(target, [lacking, held]) == "failed conflict", direction
        assert run(target, [held, lacking]) == "failed conflict", direction
    assert run(target, [own, other]).startswith("restored ")
    with target.admin() as admin:
        restored = {str(found) for (found,) in admin.execute(f"SELECT credential_id FROM hub.{TABLE}").fetchall()}
    assert restored == set(records.values())
