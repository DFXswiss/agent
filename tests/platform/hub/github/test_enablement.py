"""U-HUB-github (ADR-113): which GitHub account writes. An admin of the organization enables a company record for
workgroups of that organization (`PUT /v1/github-identities/{id}/workgroups`, the complete list, `github.enablement`
audit); only there may a task choose it and a workgroup make it its default. Taking a workgroup off the list drops its
default naming the record. Members see the enablement in their list, devices in their state. A private organization
never uses a company record: no enablement, no default, no task choice."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.github import identities
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import NO_CONTRACT, Studio
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import new_id


def _enable(caller: Any, record_id: str, wgs: list[str], **options: Any) -> Any:
    return caller.browser.put(f"/v1/github-identities/{record_id}/workgroups", json={"wg_ids": wgs}, **options)


def _reconciles(published: MemoryPublisher) -> list[str]:
    return sorted(str(item.audience.id) for item in published.items() if item.frame == "reconcile")


def test_an_admin_enables_a_company_account_for_workgroups(studio: Studio, published: MemoryPublisher) -> None:
    admin, writer, device = studio.scene.admin, studio.scene.writer, studio.scene.device
    studio.announce()
    record_id = studio.created_company()["header"]["id"]
    published.clear()
    response = _enable(admin, record_id, [studio.scene.wg])
    assert (response.status_code, response.json()) == (200, {})
    assert _reconciles(published) == sorted([device.id, studio.scene.other_device.id])
    [(actor_kind, actor_id, _device, target_kind, target_id, detail)] = studio.audit("github.enablement")
    assert (actor_kind, str(actor_id), target_kind, target_id) == ("user", admin.id, "credential", record_id)
    assert detail == {"workgroups": 1, "added": 1, "removed": 0}
    listed = writer.browser.get("/v1/me/github-identities").json()["enablement"]
    assert listed == [{"identity_id": record_id, "wg_id": studio.scene.wg}]
    state = studio.desk.client(device).get("/v1/device/state").json()
    assert state["github_enablement"] == [{"identity_id": record_id, "wg_id": studio.scene.wg}]
    published.clear()
    assert _enable(admin, record_id, [studio.scene.wg]).status_code == 200  # unchanged
    assert len(studio.audit("github.enablement")) == 1
    assert _reconciles(published) == []
    # the workgroup's default goes when the workgroup goes off the list
    put = writer.browser.put(f"/v1/github-defaults/wg/{studio.scene.wg}", json={"identity_id": record_id})
    assert put.status_code == 200
    assert _enable(admin, record_id, []).status_code == 200
    assert studio.audit("github.enablement")[-1][5] == {"workgroups": 0, "added": 0, "removed": 1}
    assert studio.rows("SELECT count(*) FROM hub.github_default") == [(0,)]
    assert studio.rows("SELECT count(*) FROM hub.github_enablement") == [(0,)]
    assert studio.desk.client(device).get("/v1/device/state").json()["github_enablement"] == []
    # rule E-66: the enablement and the default that went with it are kept in row_history (by the workgroup)
    pool = studio.desk.hub.pool
    [enabled] = history(pool, "github_enablement", "delete")
    assert (enabled[1], enabled[3], enabled[4]) == (
        {"identity_id": record_id, "wg_id": studio.scene.wg},
        "wg",
        studio.scene.wg,
    )
    [default] = history(pool, "github_default", "delete")
    assert (default[2]["identity_id"], default[3], default[4]) == (record_id, "wg", studio.scene.wg)


@pytest.mark.parametrize("case", ["member", "personal", "unknown", "other_org_wg", "duplicate", "bad_id"])
def test_refused_enablements(studio: Studio, case: str) -> None:
    admin, writer, stranger = studio.scene.admin, studio.scene.writer, studio.scene.stranger
    studio.announce()
    company = studio.created_company()["header"]["id"]
    wg = studio.scene.wg
    caller, record_id, wgs, expected = {
        "member": (writer, company, [wg], (403, "forbidden")),
        "personal": (admin, studio.created(admin)["header"]["id"], [wg], (403, "identity_forbidden")),
        "unknown": (admin, new_id(), [wg], (404, "not_found")),
        "other_org_wg": (admin, company, [new_id()], (404, "not_found")),
        "duplicate": (admin, company, [wg, wg], (400, "request_invalid")),
        "bad_id": (stranger, "not-a-uuid", [wg], (404, "not_found")),
    }[case]
    response = _enable(caller, record_id, wgs, extensions=NO_CONTRACT)
    assert (response.status_code, response.json()["error"]) == expected
    assert studio.rows("SELECT count(*) FROM hub.github_enablement") == [(0,)]


def test_an_archived_workgroup_is_refused_in_the_list(studio: Studio) -> None:
    """03-api: the list names active workgroups of the record's organization; an archived one is `404`."""
    admin = studio.scene.admin
    studio.announce()
    company = studio.created_company()["header"]["id"]
    studio.execute("UPDATE hub.wg SET archived_seq = 1 WHERE id = %s", studio.scene.wg)
    response = _enable(admin, company, [studio.scene.wg], extensions=NO_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (404, "not_found")
    assert studio.rows("SELECT count(*) FROM hub.github_enablement") == [(0,)]


def test_the_list_names_only_workgroups_the_caller_reads(studio: Studio) -> None:
    """`GET /v1/me/github-identities`: a member sees the enablement of the workgroups it reads, an admin of the
    organization every workgroup's; a default naming a company record in a private organization is left out."""
    admin, writer = studio.scene.admin, studio.scene.writer
    studio.announce()
    company = studio.created_company()["header"]["id"]
    assert _enable(admin, company, [studio.scene.wg]).status_code == 200
    unread = new_id()  # a workgroup of the organization the writer has no access to
    studio.execute(
        "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, now())",
        company,
        unread,
        admin.id,
    )
    seen = writer.browser.get("/v1/me/github-identities").json()["enablement"]
    assert seen == [{"identity_id": company, "wg_id": studio.scene.wg}]
    everything = admin.browser.get("/v1/me/github-identities").json()["enablement"]
    assert sorted(item["wg_id"] for item in everything) == sorted([studio.scene.wg, unread])
    assert admin.browser.put(f"/v1/github-defaults/org/{studio.org}", json={"identity_id": company}).status_code == 200
    assert [item["scope"] for item in writer.browser.get("/v1/me/github-identities").json()["defaults"]] == ["org"]
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
    assert writer.browser.get("/v1/me/github-identities").json()["defaults"] == []


def test_a_private_organization_never_uses_a_company_account(studio: Studio) -> None:
    admin, writer = studio.scene.admin, studio.scene.writer
    studio.announce()
    company = studio.created_company()["header"]["id"]
    assert _enable(admin, company, [studio.scene.wg]).status_code == 200
    task, _session = studio.scene.start_session()
    studio.execute("UPDATE hub.org SET private = true WHERE id = %s", studio.org)
    refusals = [
        _enable(admin, company, [studio.scene.wg]),
        admin.browser.put(f"/v1/github-defaults/org/{studio.org}", json={"identity_id": company}),
        writer.browser.put(f"/v1/github-defaults/wg/{studio.scene.wg}", json={"identity_id": company}),
        writer.browser.put(f"/v1/tasks/{task}/github-identity", json={"identity_id": company}),
    ]
    for response in refusals:
        assert (response.status_code, response.json()) == (403, {"error": "identity_forbidden"})
    own = studio.created(writer)["header"]["id"]
    assert writer.browser.put(f"/v1/tasks/{task}/github-identity", json={"identity_id": own}).status_code == 200


def test_an_unknown_organization_counts_as_private(studio: Studio) -> None:
    with studio.hub.pool.connection() as connection:
        assert identities.is_private(connection, new_id()) is True
        assert identities.is_private(connection, studio.org) is False


MIGRATIONS = Path(migrate.__file__).with_name("migrations")
AT = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
FILL = {
    "text": "idle",
    "integer": 1,
    "bigint": 1,
    "smallint": 1,
    "boolean": False,
    "jsonb": "{}",
    "bytea": bytes(64),
    "ARRAY": [],
}


def _row(writer: psycopg.Connection[Any], table: str, **columns: Any) -> None:
    """A row of `table` with `columns` and a placeholder for every other required column (the schema before 0052)."""
    required = writer.execute(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = 'hub'"
        " AND table_name = %s AND is_nullable = 'NO' AND column_default IS NULL",
        (table,),
    ).fetchall()
    values = dict(columns)
    for name, kind in required:
        if name not in values:
            values[name] = AT if kind.startswith("timestamp") else (uuid7() if kind == "uuid" else FILL[kind])
    marks = ", ".join(["%s"] * len(values))
    writer.execute(f"INSERT INTO hub.{table} ({', '.join(values)}) VALUES ({marks})", list(values.values()))


def test_the_migration_enables_what_defaults_and_choices_name(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration 0060: nothing changes for an existing setup - every company record a workgroup default, an
    organization default or a task choice names is enabled for the workgroups it applies to, never in a private
    organization; a row goes away with its record."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < "0060"]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    team, private, user = uuid7(), uuid7(), uuid7()
    wg_one, wg_two, wg_private = uuid7(), uuid7(), uuid7()
    by_wg, by_org, by_task, in_private, unused = (uuid7() for _ in range(5))
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _row(writer, "org", id=team, private=False, default_wg=wg_one)
        _row(writer, "org", id=private, private=True, default_wg=wg_private)
        for wg, org, default in ((wg_one, team, True), (wg_two, team, False), (wg_private, private, True)):
            _row(writer, "wg", id=wg, org_id=org, is_default=default)
        for record, owner in ((by_wg, team), (by_org, team), (by_task, team), (in_private, private), (unused, team)):
            _row(writer, "credential", id=record, owner_id=owner, kind="github", owner_kind="org", is_primary=False)
        for scope, scope_id, record in (("wg", wg_two, by_wg), ("org", team, by_org), ("org", private, in_private)):
            _row(writer, "github_default", scope=scope, scope_id=scope_id, identity_id=record, set_by=user)
        _row(writer, "task", org_id=team, wg_id=wg_two, owner_id=user, github_identity=by_task)
        _row(writer, "task", org_id=private, wg_id=wg_private, owner_id=user, github_identity=in_private)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        enabled = writer.execute("SELECT identity_id, wg_id FROM hub.github_enablement").fetchall()
        expected = {(by_wg, wg_two), (by_org, wg_one), (by_org, wg_two), (by_task, wg_two)}
        assert {(str(record), str(wg)) for record, wg in enabled} == expected
        writer.execute("DELETE FROM hub.credential WHERE id = %s", (by_org,))
        assert writer.execute("SELECT count(*) FROM hub.github_enablement").fetchone() == (2,)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
