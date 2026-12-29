"""U-HUB-models (05-runner.md section 10.6, ADR-1882): what the runner's own pollers report of a login, taken to the
hub's decision whether its record serves (`agent_hub.models.access.needing_login`), for both programs and for a person
and an organization."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_cli.pg import create_database, drop_database
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.models import access
from agent_hub.scheduler import settings
from agent_hub.usage import binding
from agent_runner.quota import claims
from agent_runner.store.migrate import migrate
from tests.platform.hub.conftest import TEST_POSTGRES
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current
from tests.platform.hub.models.test_org_program_records import _sessions
from tests.platform.hub.models.test_program_limits import _now, _record
from tests.platform.hub.models.test_program_quota import announce, as_central
from tests.platform.hub.models.test_review_child_org import _again
from tests.platform.runner.conftest import _elected_at_an_older_hub
from tests.platform.runner.credentials.identity_kit import ORG_A
from tests.platform.runner.credentials.kit import ALICE
from tests.platform.runner.quota import test_passing_renewal_failures as failures
from tests.platform.runner.quota.test_program_quota import quota_items

# the runner's scenes run here outside its suites: without this fixture no poller may renew, so none is ever refused
__all__ = ["_elected_at_an_older_hub"]


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The test hub's configuration bound for the decision and for the `quota` handler."""
    settings.bind(keys.hub.config)
    binding.bind(keys.hub.config)
    yield
    binding.unbind()
    settings.unbind()


@pytest.fixture(autouse=True)
def named_for_the_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's hub names the device right before a renewal, as in the runner's own suites (`quota.claims`): the
    scene gives its pollers their state by hand."""

    async def named(_context: Any, _owner: str) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(claims, "named_now", named)


@pytest.fixture
def org_records(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str]:
    """`(session, its record, another record)` of an organization whose device is a central executor that measures."""
    found = _sessions(keys)
    as_central(keys, monkeypatch, keys.bill.meter.low, keys.device)
    return found


@pytest.fixture
def runner_store() -> Iterator[str]:
    """The migrated store of a runner beside the hub's database."""
    admin, name = os.environ[TEST_POSTGRES], "t_need_" + uuid.uuid4().hex[:12]
    dsn = create_database(admin, name)
    assert migrate(dsn).status == "applied"
    yield dsn
    drop_database(admin, name)


def _reported(dsn: str, kind: str, holder: str, *, forbidden: bool) -> list[dict[str, Any]]:
    """What the runner's own pollers report of a login of `kind` whose access token the usage endpoint answers with
    `403` (`forbidden`), or with `401` while the provider refuses its renewal."""
    found: list[dict[str, Any]] = []

    async def body(scene: failures.Scene, provider: failures.Provider) -> None:
        if forbidden:
            provider.refused, provider.forbidden = set(), {"access-0"}
        provider.broken = httpx.Response(400, json={"error": "invalid_grant"})
        await scene.tick(failures.NOW)
        await scene.tick(failures.NOW + 1)
        found.extend(await quota_items(scene.env))

    failures.run(dsn, kind, ALICE if holder == "person" else ORG_A, body)
    return found


@pytest.mark.parametrize("forbidden", [True, False], ids=["usage-403", "renewal-refused"])
@pytest.mark.parametrize("holder", ["person", "organization"])
@pytest.mark.parametrize("kind", ["claude_subscription", "openai_subscription"])
def test_a_403_of_the_usage_endpoint_keeps_the_record_serving(
    keys: Keys, org_records: tuple[str, str, str], runner_store: str, *, kind: str, holder: str, forbidden: bool
) -> None:
    """From the runner's report to the hub's decision, for both programs and both owners: a `403` for the reading of a
    quota proves no dead login, so the record stays in service, and only the hub names the refused reading as a need of
    its own (`unreadable`, ADR-1892 section 6f). A renewal the provider refused is reported and takes the record out of
    service."""
    meter, session, first = keys.bill.meter, org_records[0], org_records[1]
    device, owner, record = keys.device, keys.org, first
    if holder == "person":
        device, owner = meter.low, keys.bill.scene.writer.id
        meter.subscribe(keys.bill.scene.writer)
        _record(keys, "subscription")
        [(record,)] = keys.rows(
            "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", owner
        )
    if kind == "claude_subscription":
        record = _further(keys, owner, "user" if holder == "person" else "org")
    # the scene stores the organization's record ahead of the hub's clock, and only a report since then counts
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", _now(keys), record)
    meter.desk.online(device)
    announce(keys, device)
    items = _reported(runner_store, kind, holder, forbidden=forbidden)
    assert items
    for item in items:
        body = {**item, "owner_id": owner, "subscription_id": record, "fetched_at": format_time(_now(keys))}
        assert meter.status("quota", body, device) == ("ok", None)
        announce(keys, device)
    with keys.hub.pool.connection() as connection:
        refused = access.needing_login(connection, [UUID(record)])
    causes = keys.rows("SELECT cause FROM hub.subscription_need WHERE credential_id = %s", record)
    if forbidden:
        assert (causes, refused) == ([("unreadable",)], set())
        unreadable = "SELECT unreadable FROM hub.subscription_quota WHERE credential_id = %s"
        assert keys.rows(unreadable, record) == [(True,)]
    else:
        assert causes == [("renewal_failed",)]
        assert refused == {record}
    if (holder, kind) == ("organization", "openai_subscription"):
        _again(keys, session)
        assert (_current(keys, session)[3] == first) is forbidden


def _further(keys: Keys, owner: str, owner_kind: str) -> str:
    """A further subscription of the first program."""
    record, now = str(uuid7()), _now(keys)
    keys.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " owner_kind, created_at, is_primary)"
        " VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, %s, %s, %s, false)",
        record, owner, b"ct", bytes(64), now, owner_kind, now,
    )  # fmt: skip
    return record
