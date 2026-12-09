"""U-HUB-passkeys (jobs): orphaned registrations are released after 24 h (03-api.md section 4.1, ADR-026) and
ceremonies are purged after one day (02-data-model.md section 2.1); fake clock throughout."""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta
from typing import Any

import pytest

from agent_core.signing import b64url_encode
from agent_hub.auth import jobs
from agent_hub.auth.ceremonies import credential_reference
from agent_hub.auth.fields import decode
from agent_hub.errors import HubError
from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.auth.authenticator import Account, FakeBrowser, seed_invite
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.kept import history

DAY = 24 * 3600
USER_TABLES = (
    ("principal", "id"),
    ("user_identity", "user_id"),
    ("user_settings", "user_id"),
    ("identity_bundle", "user_id"),
    ("passkey", "user_id"),
    ("browser_session", "user_id"),
    ("ceremony", "user_id"),
    ("key_wrap", "recipient_id"),
    ("scope_epoch", "scope_id"),
)


def rows(hub: HubHarness, query: str, *params: Any) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def user_rows(hub: HubHarness, user_id: str) -> dict[str, int]:
    return {
        table: int(rows(hub, f"SELECT count(*) FROM hub.{table} WHERE {column} = %s", uuid.UUID(user_id))[0][0])
        for table, column in USER_TABLES
    }


def release(hub: HubHarness) -> int:
    return jobs.release_orphan_registrations(hub.app.state.hub)


@pytest.fixture
def orphan(browser: FakeBrowser) -> tuple[str, Account]:
    invite = seed_invite(browser.hub)
    account = browser.register(invite)
    browser.login(account)
    return invite, account


def test_the_jobs_are_registered() -> None:
    names = [job.name for job in concat_sequences(JOBS)]
    assert {"auth.orphan_registrations", "auth.ceremony_purge"} <= set(names)
    assert all(isinstance(job, Job) for job in jobs.JOBS)


def test_a_registration_without_accept_is_released_after_24_hours(
    browser: FakeBrowser, orphan: tuple[str, Account]
) -> None:
    hub = browser.hub
    invite, account = orphan
    assert all(user_rows(hub, account.user_id).values())
    hub.clock.advance(DAY - 1)
    assert release(hub) == 0
    hub.clock.advance(1)
    assert release(hub) == 1
    assert set(user_rows(hub, account.user_id).values()) == {0}
    assert rows(hub, "SELECT registered_user, registered_at FROM hub.invite") == [(None, None)]
    [(actor_kind, target, detail)] = rows(
        hub, "SELECT actor_kind, target_id, detail FROM hub.audit WHERE action = 'invite.release'"
    )
    assert (actor_kind, target, detail) == ("hub", invite, {"invite_id": invite, "kind": "user"})
    # The invitation is usable again until it expires.
    assert browser.register_begin(invite).status_code == 200
    assert release(hub) == 0


def test_a_released_registration_is_kept_without_its_secrets(browser: FakeBrowser, orphan: tuple[str, Account]) -> None:
    """Rule E-66: every row the release deletes and the invitation's reset are kept in `row_history` (selected by the
    user), without the sealed bundle, the ceremony challenge and the key wraps; the user stays unable to sign in."""
    hub = browser.hub
    invite, account = orphan
    user = uuid.UUID(account.user_id)
    hub.clock.advance(DAY)
    assert release(hub) == 1
    kept = rows(
        hub,
        "SELECT table_name, op, old_values, sel_kind, sel_id FROM hub.row_history WHERE sel_id = %s"
        " ORDER BY changed_at, table_name",
        user,
    )
    deleted = {table for table, op, *_ in kept if op == "delete"}
    assert deleted >= {table for table, _ in USER_TABLES}
    assert {(kind, sel) for *_, kind, sel in kept} == {("user", user)}
    values = {table: old for table, op, old, *_ in kept if op == "delete"}
    assert "ct" not in values["identity_bundle"]
    assert {"challenge", "hub_value"}.isdisjoint(values["ceremony"])
    assert "wrap" not in values["key_wrap"]
    assert values["passkey"]["user_id"] == account.user_id
    # the registration set the invitation's user (kept: it had none), the release reset it (kept: the user)
    [(old,)] = rows(
        hub,
        "SELECT old_values FROM hub.row_history WHERE table_name = 'invite' AND op = 'update'"
        " AND old_values ->> 'registered_user' IS NOT NULL",
    )
    assert (old["registered_user"], old["registered_at"] is not None) == (account.user_id, True)
    assert "package_ct" not in old
    # the readers treat the user as gone, exactly as before
    assert set(user_rows(hub, account.user_id).values()) == {0}
    with pytest.raises(AssertionError):
        browser.login(account)
    assert rows(hub, "SELECT registered_user FROM hub.invite WHERE id = %s", invite) == [(None,)]


def test_a_released_registration_keeps_its_telegram_bot_row_removed(
    browser: FakeBrowser, orphan: tuple[str, Account]
) -> None:
    """ADR-706 section 2 (the hub never deletes a row, E-66): the user's `telegram_bot` record goes with the released
    registration, its plaintext mirror row stays - marked `removed_at` and unclaimed, as when the record is deleted;
    another user's row is untouched."""
    hub = browser.hub
    _, account = orphan
    other = uuid.uuid4()
    insert = (
        "INSERT INTO hub.telegram_bot_use (id, credential_id, owner_id, bot_id, state, claimed)"
        " VALUES (%s, %s, %s, %s, 'ok', true)"
    )
    with hub.pool.connection() as connection:
        connection.execute(insert, (uuid.uuid4(), uuid.uuid4(), uuid.UUID(account.user_id), 123456))
        connection.execute(insert, (uuid.uuid4(), uuid.uuid4(), other, 654321))
    hub.clock.advance(DAY)
    assert release(hub) == 1
    query = "SELECT state, claimed, removed_at FROM hub.telegram_bot_use WHERE owner_id = %s"
    assert rows(hub, query, uuid.UUID(account.user_id)) == [("ok", False, hub.clock())]
    assert rows(hub, query, other) == [("ok", True, None)]


def test_an_accepted_invitation_keeps_the_user(browser: FakeBrowser, orphan: tuple[str, Account]) -> None:
    hub = browser.hub
    _, account = orphan
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.invite SET used_at = %s, used_by = %s", (hub.clock(), uuid.UUID(account.user_id))
        )
    hub.clock.advance(2 * DAY)
    assert release(hub) == 0
    assert user_rows(hub, account.user_id)["principal"] == 1


@pytest.mark.parametrize(
    "membership",
    [
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%(org)s, %(user)s, 'user',"
        " 'member', 1)",
        "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%(user)s, 'inviter', 1)",
    ],
    ids=["org-member", "platform-role"],
)
def test_a_user_who_joined_otherwise_is_kept(
    browser: FakeBrowser, orphan: tuple[str, Account], membership: str
) -> None:
    hub = browser.hub
    _, account = orphan
    with hub.pool.connection() as connection:
        connection.execute(membership, {"org": uuid.uuid4(), "user": uuid.UUID(account.user_id)})
    hub.clock.advance(2 * DAY)
    assert release(hub) == 0
    assert user_rows(hub, account.user_id)["passkey"] == 1


def test_only_the_orphan_is_released(browser: FakeBrowser, orphan: tuple[str, Account]) -> None:
    hub = browser.hub
    _, first = orphan
    hub.clock.advance(DAY)
    second = browser.register(seed_invite(hub))
    assert release(hub) == 1
    assert user_rows(hub, first.user_id)["principal"] == 0
    assert user_rows(hub, second.user_id)["principal"] == 1


def test_ceremonies_are_purged_after_one_day(browser: FakeBrowser) -> None:
    hub = browser.hub
    browser.login_begin()
    hub.clock.advance(DAY - 1)
    browser.login_begin()
    assert jobs.purge_old_ceremonies(hub.app.state.hub) == 0
    hub.clock.advance(2)
    assert jobs.purge_old_ceremonies(hub.app.state.hub) == 1
    assert rows(hub, "SELECT count(*) FROM hub.ceremony") == [(1,)]
    # rule E-66: the purged ceremony is kept in row_history without its challenge and hub value
    [(op, _key, old, _kind, _sel)] = history(hub.pool, "ceremony")
    assert (op, old["kind"]) == ("delete", "login")
    assert {"challenge", "hub_value"}.isdisjoint(old)


def test_the_jobs_run_in_the_job_runner(browser: FakeBrowser, orphan: tuple[str, Account]) -> None:
    hub = browser.hub
    hub.clock.advance(DAY + 1)
    context = hub.app.state.hub
    for job in jobs.JOBS:
        job.run(context)
    assert rows(hub, "SELECT count(*) FROM hub.principal") == [(0,)]


def test_credential_reference_and_decode() -> None:
    short = secrets.token_bytes(96)
    assert credential_reference(short) == b64url_encode(short)
    assert credential_reference(secrets.token_bytes(97)).startswith("sha256:")
    assert decode("AQ") == b"\x01"
    with pytest.raises(HubError, match="request_invalid"):
        decode("AB")
    assert timedelta(seconds=jobs.ORPHAN_SECONDS) == timedelta(days=1)


def test_the_registered_user_withdraws_an_unfinished_registration(
    browser: FakeBrowser, orphan: tuple[str, Account]
) -> None:
    """KOR-22: the new passkey gave no PRF output; the browser withdraws the registration at once (no 24 h wait)."""
    hub = browser.hub
    invite, account = orphan
    session = browser.login(account)
    other = browser.register(seed_invite(hub))
    response = browser.client(session).delete("/v1/me/registration")
    assert response.status_code == 200, response.text
    assert response.json() == {}
    # nothing of the user is left, the invitation is free again, the other registration stays
    assert set(user_rows(hub, account.user_id).values()) == {0}
    assert rows(hub, "SELECT registered_user, registered_at FROM hub.invite WHERE id = %s", invite) == [(None, None)]
    assert user_rows(hub, other.user_id)["principal"] == 1
    [(actor_kind, actor, target, detail)] = rows(
        hub, "SELECT actor_kind, actor_id, target_id, detail FROM hub.audit WHERE action = 'invite.release'"
    )
    assert (actor_kind, str(actor), target, detail) == (
        "user",
        account.user_id,
        invite,
        {"invite_id": invite, "kind": "user"},
    )
    # the same link registers again right away
    again = browser.register(invite)
    assert again.user_id != account.user_id
    # the deleted session is gone with the user
    assert browser.client(session).delete("/v1/me/registration").status_code == 401


@pytest.mark.parametrize("finished", ["used", "member", "role", "released"])
def test_a_finished_account_cannot_withdraw(browser: FakeBrowser, orphan: tuple[str, Account], finished: str) -> None:
    hub = browser.hub
    _, account = orphan
    session = browser.login(account)
    with hub.pool.connection() as connection:
        if finished == "used":
            connection.execute(
                "UPDATE hub.invite SET used_at = %s, used_by = %s", (hub.clock(), uuid.UUID(account.user_id))
            )
        elif finished == "role":
            connection.execute(
                "INSERT INTO hub.platform_role (user_id, role, granted_seq) VALUES (%s, 'inviter', 1)",
                (uuid.UUID(account.user_id),),
            )
        elif finished == "released":
            # no invitation names the user any more
            connection.execute("UPDATE hub.invite SET registered_user = NULL, registered_at = NULL")
        else:
            connection.execute(
                "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
                " VALUES (%s, %s, 'user', 'member', 1)",
                (uuid.uuid4(), uuid.UUID(account.user_id)),
            )
    response = browser.client(session).delete("/v1/me/registration")
    assert response.status_code == 403
    assert response.json()["error"] == "forbidden"
    assert user_rows(hub, account.user_id)["principal"] == 1
