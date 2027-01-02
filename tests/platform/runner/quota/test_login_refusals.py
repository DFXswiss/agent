"""U-RUN-quota (ADR-1882, "Built: the need of every login"; `quota.refusals`, `quota.renewal` step 5a): what a `401` or
a `403` of the usage endpoint already led to belongs to one version of a login, also after a restart and when the hub
takes the renewal late. One rule for every login of both programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest

from agent_runner.credentials import cache, program_records, subscriptions
from agent_runner.login import unattended
from agent_runner.quota import program_renewal, refusals
from agent_runner.quota.own_logins import NEVER, device
from agent_runner.quota.own_logins import RETRY_S as RETRY_AFTER
from agent_runner.quota.program_quota import RECORDS_API
from agent_runner.quota.renewal import EARLY_RETRY_S, REFUSED_AGAIN_S, RELOGIN, RENEW_BEFORE_S, RETRY_S
from agent_runner.quota.subscription import POLL_S
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE, WALL
from ..credentials.subscription_kit import KIND, PROGRAM_KIND
from .test_need import MAILBOX, settled
from .test_passing_renewal_failures import (
    DAY,
    EVERY_LOGIN,
    NOW,
    PRIMARY,
    PROGRAM_FURTHER,
    Provider,
    Scene,
    login_of,
    run,
)
from .test_program_quota import quota_items

DENIED = httpx.Response(401, json={"error": "refresh_token_reused"})
EDITED = "edited@example.test"
"""What an owner changes in a record without a new login."""
RESTART = pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])


async def last_need(scene: Scene) -> str | None:
    """The cause of the need in the newest item that says something about it."""
    said = [item for item in await quota_items(scene.env) if "family" not in item]
    return said[-1]["need"]["cause"] if "need" in said[-1] else None


async def ticks(scene: Scene, start: float, seconds: int, step: int = 10) -> None:
    for after in range(0, seconds, step):
        await scene.tick(start + after)


def refuse_one_write(scene: Scene) -> None:
    """The hub does not take the next write of the record."""
    (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))


def lose_one_answer(scene: Scene) -> None:
    """The hub stores the next write of the record, and its answer is lost on the way back."""
    if scene.primary:
        scene.env.hub.put_lost.append("after")
        return
    stores = scene.hub.put

    def put(record_id: str, body: Any) -> tuple[int, dict[str, Any]]:
        scene.hub.put = stores  # type: ignore[method-assign]
        stores(record_id, body)
        raise httpx.ReadError("connection lost")

    scene.hub.put = put  # type: ignore[method-assign]


async def all_waiting_rows(scene: Scene) -> int:
    """The renewals that wait for their write, of every table."""
    tables = ("subscription_renewal", "credential_renewal", "program_renewal")
    return sum([len(await scene.env.rows(f"SELECT 1 FROM runner.{table}")) for table in tables])


@EVERY_LOGIN
def test_a_refresh_token_rotated_alone_reaches_a_record_edited_meanwhile(store_dsn: str, kind: str, owner: str) -> None:
    """The provider keeps the access token, and the owner edits the record while the renewal is under way: the equal
    access token proves no write, and the row is the only copy of the new refresh token."""

    async def body(scene: Scene, provider: Provider) -> None:
        tokens = {"access_token": "access-0", "refresh_token": "refresh-1", "token_type": "Bearer", "expires_in": 3600}
        provider.renewals.append(httpx.Response(200, json=tokens))
        provider.during = lambda: scene.store_login({**login_of(kind, "0"), "email": EDITED}, 2)
        await scene.tick(NOW)
        stored = scene.hub.opened(scene.id)
        assert (stored["token"], stored["refresh_token"], stored["email"]) == ("access-0", "refresh-1", EDITED)
        assert (scene.hub.served[scene.id].record["header"]["version"], provider.asked) == (3, 1)
        assert await all_waiting_rows(scene) == 0
        await scene.tick(NOW + 1)
        assert provider.asked == 1  # the renewal moved with its row: a `401` for the merged version settles
        assert await scene.causes() == ["renewal_failed"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_login_that_replaces_a_renewed_one_gets_its_own_renewal(store_dsn: str, kind: str, owner: str) -> None:
    """The owner logs in again between the renewal and its first reading; the endpoint refuses that login as well."""

    async def body(scene: Scene, provider: Provider) -> None:
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], 1)
        provider.refused.add("access-new")
        scene.store_login(login_of(kind, "new"), 3)
        await scene.notice()
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], 2)
        await scene.tick(NOW + 2)
        assert provider.reads[-1] == "access-2"
        assert await scene.causes() == []
        assert (True, None) in await scene.items()

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_login_stored_again_under_the_same_version_gets_its_own_renewal(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The record was removed and stored again: its first version was refused before, but as another login."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(DENIED)
        await scene.tick(NOW)
        assert (provider.asked, await scene.causes()) == (1, ["renewal_failed"])
        former = scene.hub.served[scene.id].record["sig"]
        provider.refused.add("access-new")
        scene.store_login(login_of(kind, "new"), 1)
        await scene.notice()
        async with scene.env.pool.connection() as conn:
            assert not await subscriptions.stands(conn, owner, (scene.id, 1, former), primary=scene.primary)
            stored = (scene.id, 1, scene.hub.served[scene.id].record["sig"])
            assert await subscriptions.stands(conn, owner, stored, primary=scene.primary)
        await scene.tick(NOW + 1)  # within the wait of the refused renewal
        assert (provider.reads[-1], provider.asked) == ("access-new", 2)
        await scene.tick(NOW + 2)
        assert provider.reads[-1] == "access-1"
        assert await scene.causes() == ["renewal_failed"]
        assert (True, None) in await scene.items()

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_record_without_a_login_stored_again_under_the_same_version_is_told_with_its_need(
    store_dsn: str, kind: str, owner: str
) -> None:
    """What the login before it needed - nothing - is not said of the one in its place."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.clear()
        await scene.tick(NOW)
        assert (await scene.causes(), (True, None) in await scene.items()) == ([], True)
        ended = {name: value for name, value in login_of(kind, "new").items() if name not in ("token", "refresh_token")}
        scene.store_login({**ended, "relogin": RELOGIN}, 1)
        await scene.notice()
        await scene.tick(NOW + 1)
        assert await scene.causes() == ["renewal_failed"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_refused_renewal_does_not_hold_back_the_renewal_of_the_next_login(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(DENIED)
        await scene.tick(NOW)
        assert await scene.causes() == ["renewal_failed"]
        provider.refused.add("access-new")
        scene.store_login(login_of(kind, "new"), 2)
        await scene.notice()
        await scene.tick(NOW + 1)  # within the wait of the refused renewal
        assert (provider.reads[-1], provider.asked) == ("access-new", 2)
        await scene.tick(NOW + 2)
        assert provider.reads[-1] == "access-1"
        assert await scene.causes() == ["renewal_failed"]
        assert (True, None) in await scene.items()

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("version", [1, 2], ids=["stored-again", "newer"])
def test_a_login_that_is_due_is_renewed_within_the_wait_of_the_one_before_it(
    store_dsn: str, kind: str, owner: str, version: int
) -> None:
    """The endpoint takes the new login, so no `401` asks for its renewal: only its own end does."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(httpx.ConnectError)
        await scene.tick(NOW)
        assert (provider.asked, await scene.items()) == (1, [])
        scene.store_login({**login_of(kind, "new"), "expires_at": time_text(NOW + RETRY_S)}, version)
        await scene.notice()
        await scene.tick(NOW + 1)
        assert provider.asked == 2
        assert scene.hub.opened(scene.id)["token"] == "access-1"
        await scene.tick(NOW + 2)
        assert (provider.reads[-1], provider.asked) == ("access-1", 2)
        assert (await scene.causes(), (True, None) in await scene.items()) == ([], True)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@RESTART
@pytest.mark.parametrize("write", ["refused", "answer-lost"])
def test_a_renewal_the_hub_takes_late_is_the_only_one_after_a_401(
    store_dsn: str, kind: str, owner: str, restart: bool, write: str
) -> None:
    """The provider renews the login, the write at the hub fails and arrives later: a `401` for the renewed login
    settles that it is refused, without another renewal."""

    async def body(scene: Scene, provider: Provider) -> None:
        if write == "refused":
            refuse_one_write(scene)
        else:
            lose_one_answer(scene)
        provider.refused.add("access-1")
        await scene.tick(NOW)
        assert (provider.reads, provider.asked, await scene.items()) == (["access-0"], 1, [])
        if restart:
            scene.start()
        await ticks(scene, NOW + 1, int(POLL_S))  # the refused login is read again only with its next round
        assert (provider.reads[-1], provider.reads.count("access-1"), provider.asked) == ("access-1", 1, 1)
        assert await scene.causes() == ["renewal_failed"]
        [(renewed, refused)] = await scene.env.rows("SELECT renewed_version, refused_version FROM runner.login_refusal")
        assert (renewed, refused) == (None, scene.hub.served[scene.id].record["header"]["version"])

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_restart_renews_a_login_that_stays_refused_no_second_time_within_a_day(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.add("access-1")
        await scene.tick(NOW)
        await scene.tick(NOW + 1)
        assert (provider.asked, await last_need(scene)) == (1, "renewal_failed")
        scene.start()
        await scene.tick(NOW + 60)
        assert (provider.reads[-1], provider.asked, await last_need(scene)) == ("access-1", 1, "renewal_failed")
        scene.start()
        await scene.tick(NOW + 1 + REFUSED_AGAIN_S)
        assert provider.asked == 2

    run(store_dsn, kind, owner, body)


@pytest.mark.parametrize(
    ("kind", "owner", "api"),
    [
        (PRIMARY, ALICE, 9),
        (KIND, ALICE, 9),
        (KIND, ORG_A, 9),
        (PROGRAM_KIND, ALICE, 9),
        (PRIMARY, ALICE, 10),
        (KIND, ALICE, 10),
        (KIND, ORG_A, 10),
        (PROGRAM_KIND, ALICE, 10),
        (PROGRAM_KIND, ORG_A, 10),
        (PROGRAM_FURTHER, ALICE, 11),
    ],
)
def test_only_a_reading_withdraws_a_need_after_a_restart(store_dsn: str, kind: str, owner: str, api: int) -> None:
    """Also towards a hub that takes only the primary reading of the second program (`subscriptions.api` 9)."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.api = api
        provider.renewals.append(DENIED)
        await scene.tick(NOW)
        assert await last_need(scene) == "renewal_failed"
        before = await scene.items()
        scene.start()
        provider.down = True
        await ticks(scene, NOW + 1, 120)
        assert await scene.items() == before  # nothing read yet: the need and its `since` at the hub stay
        provider.down, provider.refused = False, set()
        await ticks(scene, NOW + 121, 1000)
        assert await last_need(scene) is None

    run(store_dsn, kind, owner, body)


def test_a_primary_login_is_measured_from_the_level_its_quota_is_read_from() -> None:
    renewer = program_renewal.ProgramRenewer(context=None)
    renewer.primary[ALICE] = "primary"
    seen = {}
    for level in (0, 7, 8, 9, 10):
        renewer.measures = level
        seen[level] = (renewer._reads(ALICE, "primary"), renewer._reads(ALICE, "further"))
    assert seen == {0: (False, False), 7: (False, False), 8: (True, False), 9: (True, False), 10: (True, True)}


@EVERY_LOGIN
@RESTART
@pytest.mark.parametrize("version", ["same", "another"])
def test_a_403_keeps_the_need_of_its_own_version_and_withdraws_the_one_of_another(
    store_dsn: str, kind: str, owner: str, restart: bool, version: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(DENIED)
        await scene.tick(NOW)
        assert await last_need(scene) == "renewal_failed"
        if version == "another":
            scene.store_login(login_of(kind, "new"), 2)
            await scene.notice()
        if restart:
            scene.start()
        provider.refused, provider.forbidden = set(), {"access-0", "access-new"}
        read = len(provider.reads)
        await ticks(scene, NOW + 1, 120)
        await scene.tick(NOW + POLL_S + 200)  # a running device reads the refused version again with its round
        assert (len(provider.reads) > read, provider.asked) == (True, 1)
        assert await last_need(scene) == ("renewal_failed" if version == "same" else None)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("status", [401, 403])
def test_a_403_starts_no_own_login_of_the_platform(store_dsn: str, kind: str, owner: str, status: int) -> None:
    """The mailbox is there; every record of either program has an own login, and only a `401` starts it."""
    started: list[str] = []

    async def body(scene: Scene, provider: Provider) -> None:
        async def login(_context: Any, item: Any) -> str:
            started.append(item.id)
            return unattended.HUMAN_CHECK

        scene.first.login = scene.further.login = scene.renewing.login = login
        provider.broken = DENIED
        if status == 403:
            provider.refused, provider.forbidden = set(), {"access-0"}
        await ticks(scene, NOW, 600, 30)
        expected = [scene.id] if status == 401 else []
        assert started == expected
        assert await scene.causes() == ([] if status == 403 else ["renewal_failed"] * (1 + len(expected)))

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@EVERY_LOGIN
def test_a_login_without_a_refresh_token_is_reported_at_its_first_401(store_dsn: str, kind: str, owner: str) -> None:
    login = login_of(kind, "0")
    del login["refresh_token"]

    async def body(scene: Scene, provider: Provider) -> None:
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], 0)
        assert await scene.causes() == ["token_refused"]

    run(store_dsn, kind, owner, body, login=login)


@EVERY_LOGIN
def test_a_login_is_renewed_before_its_end(store_dsn: str, kind: str, owner: str) -> None:
    login = {**login_of(kind, "0"), "expires_at": time_text(NOW + RENEW_BEFORE_S - 60)}

    async def body(scene: Scene, provider: Provider) -> None:
        await scene.tick(NOW)
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-1"], 1)
        # the second program's renewer says once by an item of its own that a record needs nothing
        nothing = [(False, None)] if scene.record_kind == PROGRAM_KIND else []
        assert await scene.items() == [(True, None), *nothing]
        assert await scene.env.rows("SELECT id FROM runner.login_refusal") == []  # no `401` led to it

    run(store_dsn, kind, owner, body, login=login)


@pytest.mark.parametrize("ends", [NOW + 60, NOW + 30 * DAY], ids=["due", "not-due"])
def test_an_older_hub_gets_no_renewal_of_a_first_program_primary_login(store_dsn: str, ends: float) -> None:
    """It would refuse the write after the provider rotated the refresh token: the login is reported as before."""

    async def body(scene: Scene, provider: Provider) -> None:
        scene.takes = False
        await ticks(scene, NOW, 120)
        assert (provider.reads, provider.asked) == (["access-0"], 0)
        assert await scene.causes() == ["renewal_failed"]

    run(store_dsn, PRIMARY, ALICE, body, login={**login_of(PRIMARY, "0"), "expires_at": time_text(ends)})


ROLE = pytest.mark.parametrize("central", [True, False], ids=["central", "ordinary"])


@ROLE
@pytest.mark.parametrize(
    ("kind", "owner", "primary"),
    [
        (PRIMARY, ALICE, True),
        (KIND, ALICE, False),
        (KIND, ORG_A, False),
        (PROGRAM_KIND, ALICE, True),
        (PROGRAM_FURTHER, ALICE, False),
        (PROGRAM_KIND, ORG_A, True),
        (PROGRAM_KIND, ORG_A, False),
    ],
    ids=[
        "first-primary",
        "first-person",
        "first-organization",
        "second-primary",
        "second-person",
        "second-organization",
        "second-organization-further",
    ],
)
def test_the_device_the_hub_names_renews_every_login_in_both_roles(
    store_dsn: str, kind: str, owner: str, primary: bool, central: bool
) -> None:
    """Until a central executor measures, that device is an ordinary runner (ADR-538 step P2), for the logins of either
    program and for a person's primary one as for every other."""
    login = {**login_of(kind, "0"), "expires_at": time_text(NOW - 1)}

    async def body(scene: Scene, provider: Provider) -> None:
        scene.central = central
        if primary and not scene.primary:  # the scene holds an organization's further record: a primary one instead
            del scene.hub.served[scene.id]
            scene.id = scene.hub.add(login, owner=owner, kind=kind, primary=True)
        await ticks(scene, NOW, 120)
        assert (scene.hub.opened(scene.id)["token"], provider.asked) == ("access-1", 1)
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body, login=login)


def test_a_device_that_is_no_central_executor_any_more_still_writes_the_renewal_it_stored(store_dsn: str) -> None:
    """The row is the only copy of the refresh token the provider rotated."""

    async def body(scene: Scene, provider: Provider) -> None:
        refuse_one_write(scene)
        await scene.tick(NOW)
        assert provider.asked == 1
        scene.central = False
        await scene.tick(NOW + RETRY_S)
        assert (scene.hub.opened(scene.id)["token"], provider.asked) == ("access-1", 1)

    run(store_dsn, PRIMARY, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("late", ["403", "windows"])
def test_a_late_answer_for_the_old_version_keeps_the_mark_of_a_waiting_renewal(
    store_dsn: str, kind: str, owner: str, late: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        refuse_one_write(scene)
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], 1)
        provider.refused, provider.forbidden = {"access-1"}, ({"access-0"} if late == "403" else set())
        await scene.tick(NOW + EARLY_RETRY_S[0])  # the write waits for its own time
        assert provider.reads == ["access-0", "access-0"]
        assert await scene.env.rows("SELECT renewed_version, refused_version FROM runner.login_refusal") == [(2, None)]
        await ticks(scene, NOW + RETRY_S, 120)
        assert (provider.reads[-1], provider.asked) == ("access-1", 1)  # no second renewal
        assert await scene.causes() == ["renewal_failed"]

    run(store_dsn, kind, owner, body)


async def recreate(scene: Scene, provider: Provider) -> None:
    """A renewal of version 5 waits for its write; the record is deleted and another login stored in its place at
    version 1, which the endpoint refuses as well."""
    scene.store_login(login_of(scene.kind, "0"), 5)
    await scene.notice()
    refuse_one_write(scene)
    await scene.tick(NOW)
    assert (await waiting_rows(scene), provider.asked) == (1, 1)
    del scene.hub.served[scene.id]
    provider.refused.add("access-new")
    scene.id = scene.hub.add(login_of(scene.kind, "new"), owner=scene.owner, kind=scene.record_kind, primary=True)


async def waiting_rows(scene: Scene) -> int:
    return len(await scene.env.rows("SELECT 1 FROM runner.credential_renewal"))


@ROLE
@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND], ids=["first", "second"])
def test_a_renewal_that_waits_is_written_after_the_hub_named_another_device(
    store_dsn: str, kind: str, central: bool
) -> None:
    """Only what is stored is written, at its own time and to a hub that takes it; the provider is not asked again."""

    async def body(scene: Scene, provider: Provider) -> None:
        placed = at_hub(scene)
        refuse_one_write(scene)
        await scene.tick(NOW)
        assert (await waiting_rows(scene), provider.asked) == (1, 1)
        reads, level = list(provider.reads), scene.api
        scene.named, scene.central = False, central
        await scene.tick(NOW + 1)
        assert (await waiting_rows(scene), at_hub(scene)) == (1, placed)
        scene.takes, scene.api = False, 6
        await scene.tick(NOW + RETRY_S)
        assert (await waiting_rows(scene), at_hub(scene)) == (1, placed)
        scene.takes, scene.api = True, level
        await scene.tick(NOW + RETRY_S)
        assert (await waiting_rows(scene), scene.hub.opened(scene.id)["token"]) == (0, "access-1")
        assert (provider.reads, provider.asked) == (reads, 1)

    run(store_dsn, kind, ALICE, body)


def test_a_waiting_renewal_that_breaks_waits_and_does_not_stop_the_poller(store_dsn: str) -> None:
    tried: list[float] = []

    async def broken(item: Any, now: float) -> bool:
        tried.append(now)
        raise RuntimeError("broken row")

    async def body(scene: Scene, provider: Provider) -> None:
        refuse_one_write(scene)
        await scene.tick(NOW)
        scene.named = False
        scene.first.renewals()._flush = broken  # type: ignore[method-assign]
        for after in (RETRY_S, RETRY_S + 1, 2 * RETRY_S - 1, 2 * RETRY_S):
            await scene.tick(NOW + after)
        assert tried == [NOW + RETRY_S, NOW + 2 * RETRY_S]
        assert (await waiting_rows(scene), provider.asked) == (1, 1)
        assert f"renewal_write_failed owner={ALICE} error=RuntimeError" in scene.env.log()

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND], ids=["first", "second"])
def test_a_login_stored_at_a_lower_version_is_renewed_although_a_renewal_waited(store_dsn: str, kind: str) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        await recreate(scene, provider)
        await ticks(scene, NOW + RETRY_S, 60)
        assert (await waiting_rows(scene), provider.asked) == (0, 2)
        assert (scene.hub.opened(scene.id)["token"], provider.reads[-1]) == ("access-2", "access-2")
        assert await scene.causes() == []
        marks = "SELECT id FROM runner.login_refusal WHERE renewed_version IS NOT NULL"
        assert await scene.env.rows(marks) == []

    run(store_dsn, kind, ALICE, body)


def test_a_waiting_renewal_stays_until_the_list_proves_its_record_gone(store_dsn: str) -> None:
    """Also at a lower version of the record in its place. The rule for both programs:
    `test_a_waiting_renewal_never_goes_into_the_record_that_took_its_place`."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        await recreate(scene, provider)
        scene.hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        await scene.tick(NOW + RETRY_S)
        assert (await waiting_rows(scene), provider.asked) == (1, 1)
        kept = f"pending_kept id={old} error=CredentialUnavailable reason=refused code=request_invalid record=unproven"
        assert kept in scene.env.log()
        scene.hub.list_refusals.clear()
        await scene.tick(NOW + 2 * RETRY_S)
        assert await waiting_rows(scene) == 0
        assert f"pending_dropped id={old} reason=gone" in scene.env.log()

    run(store_dsn, PRIMARY, ALICE, body)


def test_a_waiting_renewal_stays_while_the_record_in_its_place_is_not_read(store_dsn: str) -> None:
    """The list proves the old record gone, and both reads of the owner fail, the one of the list and the one for the
    new record: the row stays, and the next try ends it and measures the new login."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        await recreate(scene, provider)
        listing = scene.hub.listing

        def failing(query: dict[str, list[str]]) -> tuple[int, dict[str, Any]]:
            scene.env.hub.get_refusals.extend([(503, {"error": "unavailable"})] * 2)
            return listing(query)

        scene.hub.listing = failing  # type: ignore[method-assign]
        await scene.tick(NOW + RETRY_S)
        assert (await waiting_rows(scene), provider.asked) == (1, 1)
        kept = f"pending_kept id={old} error=CredentialUnavailable reason=refused code=request_invalid record=gone"
        assert kept in scene.env.log()
        scene.hub.listing = listing  # type: ignore[method-assign]
        await ticks(scene, NOW + 2 * RETRY_S, 60)
        assert f"pending_dropped id={old} reason=gone" in scene.env.log()
        assert (await waiting_rows(scene), provider.asked, provider.reads[-1]) == (0, 2, "access-2")
        assert await scene.causes() == []

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND], ids=["first", "second"])
@pytest.mark.parametrize("due", [False, True], ids=["refused", "due"])
def test_a_login_stored_at_a_lower_version_is_renewed_although_its_404_was_missed(
    store_dsn: str, kind: str, due: bool
) -> None:
    """No renewal waits; the device holds the deleted record at a higher version than the one in its place."""

    async def body(scene: Scene, provider: Provider) -> None:
        ends = time_text(NOW + 60) if due else login_of(kind, "0")["expires_at"]
        scene.store_login({**login_of(kind, "0"), "expires_at": ends}, 5)
        await scene.notice()
        del scene.hub.served[scene.id]
        provider.refused.add("access-new")
        scene.id = scene.hub.add(login_of(kind, "new"), owner=ALICE, kind=scene.record_kind, primary=True)
        await ticks(scene, NOW, 120)
        assert (provider.reads[-1], provider.asked) == ("access-1", 1)
        assert scene.hub.opened(scene.id)["refresh_token"] == "refresh-1"
        assert await last_need(scene) is None

    run(store_dsn, kind, ALICE, body)


@pytest.mark.parametrize("way", ["notice", "round"])
@pytest.mark.parametrize(
    "login",
    [
        {"token": "access-0", "kind": "setup_token", "email": None},
        {"kind": "oauth_login", "email": None, "relogin": "renewal_refused"},
    ],
    ids=["setup-token", "renewal-refused"],
)
def test_a_primary_login_this_device_does_not_renew_is_replaced_at_a_lower_version(
    store_dsn: str, login: dict[str, object], way: str
) -> None:
    """Nothing here ever renews the deleted login, so no renewal reads the new one: a change notice does at once, else
    the regular list of the device that measures the owner."""

    async def body(scene: Scene, provider: Provider) -> None:
        desired = {"quota_poll_owners": [ALICE], "subscriptions": {"api": scene.api, "primary_renewal": True}}

        async def listed(at: float) -> None:
            if way == "notice":
                await program_records.reread(scene.env.context, ALICE, desired)
            else:
                await scene.further.tick(desired, at)
            await scene.tick(at)

        scene.store_login(login, 5)
        await scene.notice()
        await scene.tick(NOW)
        assert await last_need(scene) is not None
        del scene.hub.served[scene.id]
        scene.id = scene.hub.add(login_of(PRIMARY, "new"), owner=ALICE, kind=KIND, primary=True)
        scene.hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        await listed(NOW + 10)
        assert ("access-new" in provider.reads) == (way == "notice")  # the notice reads the record itself
        assert ALICE in cache.unread(scene.env.context)  # the next reconcile reads the owner again
        scene.hub.list_refusals.clear()
        await listed(NOW + 10 + POLL_S)
        assert (provider.reads[-1], provider.asked, await last_need(scene)) == ("access-new", 0, None)

    run(store_dsn, PRIMARY, ALICE, body)


def test_a_primary_login_in_the_place_of_another_is_read_again_after_a_failed_read(store_dsn: str) -> None:
    """The list proves the old login gone, and the read of the new one fails: the old one serves nobody any more, and
    the next reconcile reads the owner again."""

    async def body(scene: Scene, _provider: Provider) -> None:
        context = scene.env.context
        scene.store_login(login_of(PRIMARY, "0"), 5)
        await scene.notice()
        old = scene.id
        del scene.hub.served[old]
        scene.id = scene.hub.add(login_of(PRIMARY, "new"), owner=ALICE, kind=KIND, primary=True)
        scene.env.hub.get_refusals.append((503, {"error": "unavailable"}))
        assert await subscriptions.sync_owner(context, ALICE) is True
        assert await scene.env.rows("SELECT owner_id FROM runner.credential_cache") == []
        assert cache.unread(context) == {ALICE}
        await program_records.reread(context, ALICE, {"subscriptions": {"api": scene.api, "primary_renewal": True}})
        [(record_id, version)] = await scene.env.rows(
            "SELECT record->'header'->>'id', version FROM runner.credential_cache"
        )
        assert (record_id, version) == (scene.id, 1)

    run(store_dsn, PRIMARY, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("refused", [False, True], ids=["works", "refused"])
def test_a_401_renews_no_login_that_replaced_the_refused_one(
    store_dsn: str, kind: str, owner: str, refused: bool
) -> None:
    """The owner logs in again while the old login is read, and this device meets the new one only when it fetches the
    record for the renewal. The new login is read first, and renewed only after a `401` of its own."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.reading = lambda: scene.store_login(login_of(kind, "new"), 2)
        if refused:
            provider.refused.add("access-new")
        await scene.tick(NOW)
        assert (provider.reads, provider.asked, await scene.items()) == (["access-0"], 0, [])
        await ticks(scene, NOW + 1, 120)
        expected = (["access-0", "access-new", "access-1"], 1) if refused else (["access-0", "access-new"], 0)
        assert (provider.reads, provider.asked) == expected
        assert await scene.causes() == []

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_failing_read_while_a_refusal_is_marked_is_tried_again(store_dsn: str, kind: str, owner: str) -> None:
    """The owner edits the record while the provider refuses its renewal, so the mark needs a second read of the record,
    and that read fails: nothing else stops, and the refusal is marked with the next try."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = httpx.Response(400, json={"error": "invalid_grant"})
        unavailable = (503, {"error": "unavailable"})

        def edited() -> None:
            scene.store_login({**login_of(kind, "0"), "email": EDITED}, 2)
            if scene.primary:
                scene.env.hub.get_refusals.append(unavailable)
            else:
                scene.hub.refusals[scene.id] = unavailable

        provider.during = edited
        await scene.tick(NOW)
        assert (provider.asked, await scene.items()) == (1, [])
        assert "relogin_failed" in scene.env.log()
        scene.hub.refusals.clear()
        await ticks(scene, NOW + 1, 300)
        served = scene.hub.opened(scene.id)
        assert (served["relogin"], served["email"], "token" in served) == ("renewal_refused", EDITED, False)
        assert set(await scene.causes()) == {"renewal_failed"}

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize(("after", "asked"), [(REFUSED_AGAIN_S - 60, 1), (REFUSED_AGAIN_S, 2)], ids=["within", "later"])
def test_a_renewed_login_first_read_after_a_day_gets_another_renewal(
    store_dsn: str, kind: str, owner: str, after: float, asked: int
) -> None:
    """The mark of a renewal holds as long as the one of a refusal: another device may have measured the login."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.add("access-1")
        await scene.tick(NOW)
        assert (provider.reads, provider.asked) == (["access-0"], 1)
        scene.start()
        await scene.tick(NOW + after)
        assert (provider.reads[-1], provider.asked) == ("access-1", asked)
        assert await scene.causes() == ([] if asked == 2 else ["renewal_failed"])

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_a_mark_an_older_release_noted_without_a_time_holds_until_a_reading_settles(
    store_dsn: str, kind: str, owner: str
) -> None:
    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused.add("access-1")
        await scene.tick(NOW)
        async with scene.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.login_refusal SET renewed_at = NULL")
        await scene.tick(NOW + DAY + 1)
        assert (provider.reads[-1], provider.asked) == ("access-1", 1)
        assert await scene.causes() == ["renewal_failed"]

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
def test_only_a_document_with_windows_ends_the_marks(store_dsn: str, kind: str, owner: str) -> None:
    """One without windows is reported nowhere: the need at the hub stays, and so does what a later `403` reads."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = DENIED
        await scene.tick(NOW)
        assert await last_need(scene) == "renewal_failed"
        before = await scene.items()
        provider.refused, provider.empty = set(), True
        await scene.tick(NOW + REFUSED_AGAIN_S)
        marks = "SELECT refused_version FROM runner.login_refusal"
        assert (len(provider.reads), await scene.env.rows(marks), await scene.items()) == (2, [(1,)], before)
        provider.empty = False
        await scene.tick(NOW + REFUSED_AGAIN_S + POLL_S)
        assert (len(provider.reads), await scene.env.rows(marks), await last_need(scene)) == (3, [], None)

    run(store_dsn, kind, owner, body)


OWN_LOGIN = pytest.mark.parametrize(
    ("kind", "owner"),
    [(PRIMARY, ALICE), (KIND, ALICE), (KIND, ORG_A), (PROGRAM_KIND, ALICE), (PROGRAM_KIND, ORG_A)],
    ids=["first-primary", "first-person", "first-organization", "second-person", "second-organization"],
)
"""The logins the platform makes by itself, of every poller that makes them."""
FAILED = "SELECT failed_version, failed_blocker FROM runner.login_refusal"


def own_login(scene: Scene, outcomes: list[str]) -> list[str]:
    """The platform's own login ends with `outcomes` in turn; the records it was started for."""
    started: list[str] = []

    async def login(_context: Any, item: Any) -> str:
        started.append(item.id)
        return outcomes[len(started) - 1]

    scene.first.login = scene.further.login = scene.renewing.login = login
    return started


async def named_need(scene: Scene) -> dict[str, Any]:
    """The need of the last item that names one."""
    return [dict(item["need"]) for item in await quota_items(scene.env) if "need" in item][-1]


def own_logins(scene: Scene) -> Any:
    """The poller that makes the platform's own logins of the record."""
    if scene.kind == PRIMARY:
        return scene.first
    return scene.renewing if scene.kind == PROGRAM_KIND else scene.further


async def login_ticks(scene: Scene, start: float, seconds: int = 1) -> None:
    """A round every 30 s; an own login it starts runs in a task, which ends before the next round."""
    for after in range(0, seconds, 30):
        await scene.tick(start + after)
        await settled(own_logins(scene))


@OWN_LOGIN
@pytest.mark.parametrize("status", [401, 403])
def test_an_own_login_at_a_check_for_humans_is_never_tried_again_until_a_person_logged_the_record_in(
    store_dsn: str, kind: str, owner: str, status: int
) -> None:
    """Also after a restart. The login a person made is read; once the endpoint refuses it, the platform tries anew."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = DENIED
        started = own_login(scene, [unattended.HUMAN_CHECK])
        await login_ticks(scene, NOW, 120)
        assert (started, await scene.env.rows(FAILED)) == ([scene.id], [(1, unattended.HUMAN_CHECK)])
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        if status == 403:
            provider.refused, provider.forbidden = set(), {"access-0"}
        read = len(provider.reads)
        await login_ticks(scene, NOW + 300, 600)
        assert (len(provider.reads) > read, again) == (True, [])
        needed = {"cause": "renewal_failed", "blocker": unattended.HUMAN_CHECK}
        assert await named_need(scene) == needed
        for after in (6 * 3600 + 300, DAY, 7 * DAY):
            await login_ticks(scene, NOW + after, 60)
        assert (again, await scene.env.rows(FAILED)) == ([], [(1, unattended.HUMAN_CHECK)])
        scene.store_login({**login_of(kind, "new"), "mailbox": MAILBOX}, 2)
        await scene.notice()
        await login_ticks(scene, NOW + 8 * DAY)
        assert (provider.reads[-1], again, await scene.env.rows(FAILED)) == ("access-new", [], [])
        provider.refused = {"access-new"}
        await login_ticks(scene, NOW + 9 * DAY, 60)
        assert again == [scene.id]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@RESTART
def test_an_own_login_that_fails_otherwise_is_tried_three_times_with_growing_pauses(
    store_dsn: str, kind: str, owner: str, restart: bool
) -> None:
    """A restart gives no try more and takes none away."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = DENIED
        started = own_login(scene, [unattended.LOGIN_FAILED])
        await login_ticks(scene, NOW, 120)
        assert started == [scene.id]
        if restart:
            scene.start()
        later = own_login(scene, 3 * [unattended.LOGIN_FAILED])
        at = NOW + RETRY_AFTER[0]
        await login_ticks(scene, at - 120, 60)
        assert later == []
        await login_ticks(scene, at + 120, 60)
        assert later == [scene.id]
        at += RETRY_AFTER[1]
        await login_ticks(scene, at - 120, 60)
        assert later == [scene.id]
        for after in (at + 300, NOW + DAY, NOW + 3 * DAY):
            await login_ticks(scene, after, 60)
        assert len(later) == 2
        assert await named_need(scene) == {"cause": "renewal_failed", "blocker": unattended.LOGIN_FAILED}

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@pytest.mark.parametrize("replaced", [False, True], ids=["own", "another"])
def test_an_own_login_refused_again_after_its_renewal_has_failed_and_another_login_has_not(
    store_dsn: str, kind: str, owner: str, replaced: bool
) -> None:
    """The renewal after a `401` moves an own login to one more version, and only a `401` for that one settles: it is
    the failure of the own login, so the next one waits. A login somebody stored after it is renewed alike, and its
    refusal holds no own login back."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.renewals.append(DENIED)
        provider.refused |= {"access-own", "access-other", "access-1"}
        started: list[int] = []

        async def login(_context: Any, item: Any) -> str:
            started.append(item.version)
            if len(started) > 1:
                return unattended.HUMAN_CHECK
            for version, label in enumerate(["own", *(["other"] if replaced else [])], start=2):
                scene.store_login({**login_of(kind, label), "mailbox": MAILBOX}, version)
            await scene.notice()
            return unattended.RENEWED

        own_logins(scene).login = login
        await login_ticks(scene, NOW, 1800)
        assert provider.asked == 2  # the renewal of the first login, and the one of the login stored last
        last = 4 if replaced else 3
        assert provider.reads[-1] == "access-1"
        assert scene.hub.served[scene.id].record["header"]["version"] == last
        assert started == ([1, last] if replaced else [1])
        blocker = unattended.HUMAN_CHECK if replaced else unattended.LOGIN_FAILED
        assert await scene.env.rows(FAILED) == [(last, blocker)]
        assert await named_need(scene) == {"cause": "renewal_failed", "blocker": blocker}

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
def test_a_failed_own_login_outlives_windows_of_its_token_and_ends_with_those_of_a_newer_one(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The token still works and ends soon: windows of it say nothing about the login that failed, also once the owner
    changed the record without a new login."""
    login = {**login_of(kind, "0"), "expires_at": time_text(NOW + 3 * 3600), "mailbox": MAILBOX}
    del login["refresh_token"]

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        started = own_login(scene, [unattended.HUMAN_CHECK])
        await login_ticks(scene, NOW, 120)
        assert started == [scene.id]
        assert await scene.env.rows(FAILED) == [(1, unattended.HUMAN_CHECK)]
        scene.start()
        again, read = own_login(scene, []), len(provider.reads)
        await login_ticks(scene, NOW + 300, 120)
        needed = {"cause": "token_expiring", "blocker": unattended.HUMAN_CHECK}
        assert (again, len(provider.reads) > read, await named_need(scene)) == ([], True, needed)
        assert await scene.env.rows(FAILED) == [(1, unattended.HUMAN_CHECK)]
        scene.store_login({**login, "email": EDITED}, 2)
        await scene.notice()
        await login_ticks(scene, NOW + 430, 60)
        assert (again, await named_need(scene)) == ([], needed)
        assert await scene.env.rows(FAILED) == [(1, unattended.HUMAN_CHECK)]
        scene.store_login(login_of(kind, "new"), 3)
        await scene.notice()
        await scene.tick(NOW + 500)
        assert (provider.reads[-1], await last_need(scene)) == ("access-new", None)
        assert await scene.env.rows(FAILED) == []

    run(store_dsn, kind, owner, body, login=login)


@OWN_LOGIN
@pytest.mark.parametrize("blocker", [unattended.HUMAN_CHECK, unattended.LOGIN_FAILED], ids=["outcome", "error"])
def test_a_failed_own_login_is_kept_when_it_ends_and_not_with_the_next_round(
    store_dsn: str, kind: str, owner: str, blocker: str
) -> None:
    """The daemon restarts after the login ended and before another round: it starts no second one within its time."""

    async def body(scene: Scene, provider: Provider) -> None:
        async def raising(_context: Any, _item: Any) -> str:
            raise RuntimeError("the login broke")

        poller = own_logins(scene)
        provider.broken = DENIED
        started = own_login(scene, [blocker])
        if blocker == unattended.LOGIN_FAILED:
            poller.login = raising
        for after in range(0, 120, 30):
            if not poller.logins:  # the round that starts the login is the last one
                await scene.tick(NOW + after)
        assert list(poller.logins) == [scene.id]
        await settled(poller)
        assert started == ([scene.id] if blocker == unattended.HUMAN_CHECK else [])
        assert await scene.env.rows(FAILED) == [(1, blocker)]
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        await login_ticks(scene, NOW + 120, 600)
        assert again == []
        assert await named_need(scene) == {"cause": "renewal_failed", "blocker": blocker}
        await login_ticks(scene, NOW + RETRY_AFTER[0] + 600)
        assert again == ([scene.id] if blocker == unattended.LOGIN_FAILED else [])

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@pytest.mark.parametrize("lost", [0, 1, 2], ids=["kept", "first-write-lost", "two-writes-lost"])
def test_the_next_own_login_counts_from_the_end_of_the_failed_one_whatever_was_written(
    store_dsn: str, kind: str, owner: str, lost: int
) -> None:
    """Each look at the record took the round 40 s before it started the login, and the login 500 s. The time of the
    next try is set once: a write that failed is caught up by a later round with the same time, and a restart changes
    nothing. Until then the store holds what was written at the start of the login: no other one follows. A step of the
    second program that breaks stops no other one and waits `RETRY_S`; that program's round starts the login as soon as
    it read the refusal, the first program's with the next round."""

    async def body(scene: Scene, provider: Provider) -> None:
        poller, elapsed, writes = own_logins(scene), [0.0], [0]
        keeps, restores = refusals.own_login_failed, poller.restore
        started = NOW

        async def login(_context: Any, _item: Any) -> str:
            elapsed[0] += 500
            return unattended.LOGIN_FAILED

        async def slow(item: Any) -> None:
            elapsed[0] += 40
            await restores(item)

        async def losing(*args: Any) -> None:
            writes[0] += 1
            if writes[0] <= lost:
                raise RuntimeError("the store is away")
            await keeps(*args)

        async def kept() -> list[float]:
            rows = await scene.env.rows("SELECT retry_at FROM runner.login_refusal WHERE failed_version = 1")
            return [found.timestamp() for (found,) in rows]

        provider.broken = DENIED
        poller.login, poller.clock = login, lambda: elapsed[0]
        poller.restore = slow
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "own_login_failed", losing)
            for at in (NOW, NOW + 30):
                if not poller.logins:  # the round that starts the login is the last one
                    started, elapsed[0] = at, 0.0
                    await scene.tick(at)
            await settled(poller)
            assert elapsed[0] in (540, 580)
            end = started + elapsed[0]
            retry_at = end + RETRY_AFTER[0]
            assert await kept() == [NEVER if lost else retry_at]
            assert ("own_login_not_kept" in scene.env.log()) == (lost > 0)
            if lost == 2:
                with contextlib.suppress(RuntimeError):  # what the first program's poller lets through
                    await scene.tick(end + 30)
                assert (writes[0], await kept()) == (2, [NEVER])
            await scene.tick(end + 30 + RETRY_S)
        assert (await kept(), poller.failed[scene.id][2]) == ([retry_at], retry_at)
        assert writes[0] == lost + 1  # what is stored is not written again
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        await login_ticks(scene, retry_at - 61, 60)
        assert again == []
        await login_ticks(scene, retry_at)
        assert again == [scene.id]

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@pytest.mark.parametrize("change", ["replaced", "without-mailbox", "withdrawn"])
def test_an_own_login_that_waited_uses_nothing_of_a_record_that_changed_meanwhile(
    store_dsn: str, kind: str, owner: str, change: str
) -> None:
    """Another login of the device holds the turn. The one that waits was to sign in with the mailbox of the record as
    it was before: once its owner took that away, no login starts and none counts as tried."""

    async def body(scene: Scene, provider: Provider) -> None:
        poller, turn = own_logins(scene), device(scene.env.context).turn
        provider.broken = DENIED
        started = own_login(scene, [unattended.HUMAN_CHECK])
        await turn.acquire()
        for after in (0, 30):
            if not poller.logins:
                await scene.tick(NOW + after)
        assert list(poller.logins) == [scene.id]
        if change == "withdrawn":
            async with scene.env.pool.connection() as conn:
                await conn.execute("DELETE FROM runner.credential_cache")
                await conn.execute("DELETE FROM runner.subscription_cache")
        else:
            stored_again = change == "replaced"
            fields = {**login_of(kind, "new"), "mailbox": MAILBOX} if stored_again else login_of(kind, "0")
            scene.store_login(fields, 1 if stored_again else 2)
            await scene.notice()
        turn.release()
        await settled(poller)
        assert started == []
        assert all(row == (None, None) for row in await scene.env.rows(FAILED))  # the refusal alone may be kept
        assert f"own_login_dropped id={scene.id}" in scene.env.log()
        if change != "withdrawn":
            provider.refused.add("access-new")
            await login_ticks(scene, NOW + 60, 120)  # judged anew as it is now
            assert started == ([scene.id] if stored_again else [])

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
def test_no_own_login_follows_a_check_for_humans_whose_outcome_was_never_written(
    store_dsn: str, kind: str, owner: str
) -> None:
    """The store is away when the login ends, and the daemon restarts before a round catches the write up. What was
    written before the login started allows no other one."""

    async def body(scene: Scene, provider: Provider) -> None:
        async def away(*_args: Any) -> None:
            raise RuntimeError("the store is away")

        poller, provider.broken = own_logins(scene), DENIED
        started = own_login(scene, [unattended.HUMAN_CHECK])
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "own_login_failed", away)
            for after in (0, 30):
                if not poller.logins:  # the round that starts the login is the last one
                    await scene.tick(NOW + after)
            await settled(poller)
        assert (started, f"own_login_not_kept id={scene.id}" in scene.env.log()) == ([scene.id], True)
        assert await scene.env.rows(FAILED) == [(1, unattended.LOGIN_FAILED)]
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        for at in (300, RETRY_AFTER[0] + 300, RETRY_AFTER[1] + 300, DAY, 7 * DAY):
            await login_ticks(scene, NOW + at, 60)
        assert again == []
        assert await named_need(scene) == {"cause": "renewal_failed", "blocker": unattended.LOGIN_FAILED}

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@pytest.mark.parametrize("change", ["renamed", "another", "renewed", "logged-out"])
def test_only_a_proven_new_login_ends_the_stop_after_a_check_for_humans(
    store_dsn: str, kind: str, owner: str, change: str
) -> None:
    """None of these proves a login a person made: a new name or another login whose reading gets a `403`, a renewal
    with the refresh token whose reading gives windows, and a logout, after which the record holds the former login
    again."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken, login = DENIED, {**login_of(kind, "0"), "mailbox": MAILBOX}
        started = own_login(scene, [unattended.HUMAN_CHECK])
        await login_ticks(scene, NOW, 120)
        stopped = [(1, unattended.HUMAN_CHECK)]
        assert (started, await scene.env.rows(FAILED)) == ([scene.id], stopped)
        out = {name: value for name, value in login.items() if name not in ("token", "refresh_token", "expires_at")}
        other = {**login_of(kind, "new"), "mailbox": MAILBOX}
        scene.store_login({**{"logged-out": out, "another": other}.get(change, login), "email": EDITED}, 2)
        await scene.notice()
        if change in ("renamed", "another"):
            provider.refused, provider.forbidden = set(), {"access-0", "access-new"}
        elif change == "renewed":
            provider.broken = None
        again, read = own_login(scene, [unattended.RENEWED]), len(provider.reads)
        await login_ticks(scene, NOW + 200, 120)
        if change == "logged-out":
            scene.store_login(login, 3)
            await scene.notice()
            await login_ticks(scene, NOW + 400, 60)
        assert len(provider.reads) > read
        assert provider.reads[-1] == {"renewed": "access-1", "another": "access-new"}.get(change, "access-0")
        assert (again, await scene.env.rows(FAILED)) == ([], stopped)
        # the endpoint refuses the login it has now, and the daemon restarts
        provider.refused, provider.forbidden = {"access-0", "access-1", "access-new"}, set()
        provider.broken = DENIED
        scene.start()
        again = own_login(scene, [unattended.RENEWED])
        for day in (1, 2, 7):
            await login_ticks(scene, NOW + day * DAY, 60)
        assert (again, await scene.env.rows(FAILED)) == ([], stopped)
        assert await named_need(scene) == {"cause": "renewal_failed", "blocker": unattended.HUMAN_CHECK}

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@RESTART
@pytest.mark.parametrize("version", [1, 2, 3], ids=["lower", "same", "higher"])
@pytest.mark.parametrize("works", [False, True], ids=["refused", "works"])
def test_a_login_stored_in_the_place_of_another_one_does_not_inherit_the_end_of_its_tries(
    store_dsn: str, kind: str, owner: str, *, restart: bool, version: int, works: bool
) -> None:
    """The record was removed and another login stored under its ID: what the platform's login of the former one ended
    with says nothing about it, whether the endpoint takes it or not. Before the first round that sees it the owner may
    have edited it beyond the version of the former one: the generation of the record tells them apart, not the
    version."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken = DENIED
        scene.store_login({**login_of(kind, "0"), "mailbox": MAILBOX}, 2)
        await scene.notice()
        started = own_login(scene, [unattended.HUMAN_CHECK])
        await login_ticks(scene, NOW, 120)
        assert (started, await scene.env.rows(FAILED)) == ([scene.id], [(2, unattended.HUMAN_CHECK)])
        for stored in (2, 3) if version == 3 else (version,):
            scene.hub.add(
                {**login_of(kind, "new"), "mailbox": MAILBOX, **({"email": EDITED} if stored == 3 else {})},
                owner=owner,
                kind=scene.record_kind,
                primary=scene.primary,
                version=stored,
                record_id=scene.id,
                ts=WALL + 60 * stored,
            )
            await scene.notice()
        if restart:
            scene.start()
        again = own_login(scene, [unattended.LOGIN_FAILED])
        if not works:
            provider.refused.add("access-new")
        await login_ticks(scene, NOW + 300, 120)
        assert provider.reads[-1] == "access-new"
        assert again == ([] if works else [scene.id])
        kept = [row for row in await scene.env.rows(FAILED) if row != (None, None)]  # a refusal alone may be kept
        assert kept == ([] if works else [(version, unattended.LOGIN_FAILED)])
        assert await last_need(scene) == (None if works else "renewal_failed")

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
def test_a_stop_of_an_older_release_ends_with_the_next_login_the_endpoint_takes(
    store_dsn: str, kind: str, owner: str
) -> None:
    """Its row does not name the login it is of: it is taken to be of the one the record holds at the first start, so
    windows of that one end nothing."""

    async def body(scene: Scene, provider: Provider) -> None:
        async with scene.env.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.login_refusal (id, failed_version, failed_blocker, retry_at)"
                " VALUES (%s, 1, 'human_check', now())",
                (scene.id,),
            )
        provider.refused = set()
        await login_ticks(scene, NOW, 60)
        assert provider.reads[-1] == "access-0"
        assert await scene.env.rows(FAILED) == [(1, unattended.HUMAN_CHECK)]
        scene.start()
        scene.store_login({**login_of(kind, "new"), "mailbox": MAILBOX}, 2)
        await scene.notice()
        await login_ticks(scene, NOW + 120, 60)
        assert provider.reads[-1] == "access-new"
        assert (await scene.env.rows(FAILED), own_logins(scene).failed) == ([], {})

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


@OWN_LOGIN
@pytest.mark.parametrize("at", ["during", "after"])
def test_restarts_give_an_own_login_no_new_tries(store_dsn: str, kind: str, owner: str, at: str) -> None:
    """The daemon restarts while the login runs: nobody knows whether it met a check for humans, so it is the last one.
    Or after it worked and before the endpoint refused its token: that is a failure of the three that are allowed in a
    row."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.broken, version = DENIED, 1
        runs, started = asyncio.Event(), 0

        async def login(_context: Any, item: Any) -> str:
            nonlocal started, version
            started += 1
            runs.set()
            if at == "during":
                await asyncio.Event().wait()
            version = item.version + 1
            provider.refused.add(f"access-own{started}")
            scene.store_login({**login_of(kind, f"own{started}"), "mailbox": MAILBOX}, version)
            await scene.notice()
            return unattended.RENEWED

        for day in range(10):
            scene.start()
            poller = own_logins(scene)
            poller.login = login
            runs.clear()
            for after in range(0, 120, 30):
                if not poller.logins:
                    await scene.tick(NOW + day * DAY + after)
            if poller.logins:
                await asyncio.wait_for(runs.wait(), 10)
                if at == "during":
                    await poller.stop()
                else:
                    await settled(poller)
        tries = 1 if at == "during" else 3
        assert started == tries
        [(count, gave_up)] = await scene.env.rows(
            "SELECT login_failures, retry_at > '2999-01-01' FROM runner.login_refusal"
        )
        assert (count, gave_up) == (tries, True)

    run(store_dsn, kind, owner, body, login={**login_of(kind, "0"), "mailbox": MAILBOX})


PRIMARY_LOGIN = pytest.mark.parametrize("kind", [PRIMARY, PROGRAM_KIND], ids=["first", "second"])
"""The primary records of a person: they alone are read and written without their ID, so another one can take their
place."""


async def replace_login(scene: Scene) -> None:
    """The owner deletes the login and stores another one at the same version, and the device caches it."""
    old = scene.id
    del scene.hub.served[old]
    scene.id = scene.hub.add(login_of(scene.kind, "new"), owner=scene.owner, kind=scene.record_kind, primary=True)
    await cache.fetch(scene.env.context, scene.owner, scene.record_kind)


def at_hub(scene: Scene) -> dict[str, Any]:
    """The login's sealed record as the hub holds it (`hub.opened` opens only what the device wrote)."""
    return scene.hub.served[scene.id].record


def answer_with(scene: Scene, handler: Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]) -> None:
    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    scene.first.client = scene.further.client = scene.renewing.client = scene.program.client = client


@PRIMARY_LOGIN
@pytest.mark.parametrize("answer", ["401", "403", "windows"])
def test_an_answer_for_a_replaced_login_says_nothing_about_the_one_in_its_place(
    store_dsn: str, kind: str, answer: str
) -> None:
    """Another record at the same version is cached while the old login is read: the new login is neither renewed nor
    credited with the answer, and it is read at the next tick."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        provider.refused = {"access-0"} if answer == "401" else set()
        provider.forbidden = {"access-0"} if answer == "403" else set()

        async def handler(request: httpx.Request) -> httpx.Response:
            if scene.id == old:
                await replace_login(scene)
            return provider.handler(request)

        answer_with(scene, handler)
        await scene.tick(NOW)
        assert (provider.reads, provider.asked, await items_without(scene, old)) == (["access-0"], 0, [])
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], 0)
        found = await items_without(scene, old)
        assert any("windows" in item for item in found)
        assert not any("need" in item for item in found)
        assert at_hub(scene)["header"]["version"] == 1  # never written by the device

    run(store_dsn, kind, ALICE, body)


async def items_without(scene: Scene, record_id: str) -> list[dict[str, Any]]:
    """Every item but those that name the record `record_id`."""
    return [item for item in await quota_items(scene.env) if item.get("subscription_id") != record_id]


@PRIMARY_LOGIN
def test_a_refused_renewal_says_nothing_about_the_login_that_took_its_place_meanwhile(
    store_dsn: str, kind: str
) -> None:
    """Another record at the same version is cached while the provider refuses the renewal of the old login: the new one
    gets neither its need nor its mark, is read at the next tick and has a renewal of its own."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        provider.refused.add("access-new")
        provider.renewals.append(DENIED)

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST" and scene.id == old:
                await replace_login(scene)
            return provider.handler(request)

        answer_with(scene, handler)
        await scene.tick(NOW)
        assert scene.id != old
        assert (provider.reads, provider.asked) == (["access-0"], 1)
        assert await items_without(scene, old) == []
        assert (await refusals.known(scene.env.context, scene.id)).refused is None
        assert at_hub(scene)["header"]["version"] == 1  # never written by the device
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], 2)
        await scene.tick(NOW + 2)
        assert provider.reads[-1] == "access-1"
        found = await items_without(scene, old)
        assert any("windows" in item for item in found)
        assert not any("need" in item for item in found)

    run(store_dsn, kind, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("answer", ["401", "403", "windows"])
def test_an_answer_for_a_login_says_nothing_about_a_new_one_under_the_same_record_id(
    store_dsn: str, kind: str, owner: str, answer: str
) -> None:
    """The owner logs in again under the same record ID, and the device caches the new version while the provider
    refuses the renewal of the old login (`401`) or while the old one is read. Nothing is sent of the old login, and the
    new one is read at the next tick."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = {"access-0"} if answer == "401" else set()
        provider.forbidden = {"access-0"} if answer == "403" else set()
        provider.renewals.append(DENIED)
        at, replaced = "POST" if answer == "401" else "GET", False

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal replaced
            if request.method == at and not replaced:
                replaced = True
                scene.store_login(login_of(kind, "new"), 2)
                await scene.notice()
            return provider.handler(request)

        answer_with(scene, handler)
        await scene.tick(NOW)
        asked = 1 if answer == "401" else 0
        assert (provider.reads, provider.asked, await scene.items()) == (["access-0"], asked, [])
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], asked)
        assert (True, None) in await scene.items()
        assert await scene.causes() == []
        assert at_hub(scene)["header"]["version"] == 2  # never written by the device

    run(store_dsn, kind, owner, body)


def test_a_401_without_a_renewal_says_nothing_about_the_login_that_took_its_place_meanwhile(store_dsn: str) -> None:
    """The first program's primary login: its answer is judged by the owner, the second program's by the record. The
    refused login has no refresh token, and another one is cached after its answer was compared with the cache."""

    async def body(scene: Scene, provider: Provider) -> None:
        old, renewable = scene.id, scene.first.renewable

        async def replaced(owner: str, version: int) -> Any:
            found = await renewable(owner, version)
            if provider.reads and scene.id == old:
                await replace_login(scene)
            return found

        scene.first.renewable = replaced  # type: ignore[method-assign]
        await scene.tick(NOW)
        assert scene.id != old
        assert (provider.reads, provider.asked, await quota_items(scene.env)) == (["access-0"], 0, [])
        assert (await refusals.known(scene.env.context, scene.id)).refused is None
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]
        assert await scene.items() == [(True, None)]

    login = {name: value for name, value in login_of(PRIMARY, "0").items() if name != "refresh_token"}
    run(store_dsn, PRIMARY, ALICE, body, login=login)


SAME_ID = pytest.mark.parametrize("same_id", [False, True], ids=["another-record", "stored-again"])


async def take_place(scene: Scene, *, same_id: bool) -> None:
    """Another login at the same version is cached, in a record of its own or under the ID of the former one."""
    if same_id:
        scene.store_login(login_of(scene.kind, "new"), 1)
        await scene.notice()
    else:
        await replace_login(scene)


@SAME_ID
@pytest.mark.parametrize("refused", [False, True], ids=["works", "refused"])
def test_a_401_forces_no_renewal_of_the_login_that_took_its_place_between_the_two_reads(
    store_dsn: str, same_id: bool, refused: bool
) -> None:
    """The first program's primary login: the new one, cached after the facts of the refused login were read and before
    its record was, is renewed only after a `401` of its own."""

    async def body(scene: Scene, provider: Provider) -> None:
        facts_of, placed = scene.first.facts_of, False
        if refused:
            provider.refused.add("access-new")

        async def replaced(owner: str, version: int) -> Any:
            nonlocal placed
            known = await facts_of(owner, version)
            if provider.reads and not placed:
                placed = True
                await take_place(scene, same_id=same_id)
            return known

        scene.first.facts_of = replaced  # type: ignore[method-assign]
        await scene.tick(NOW)
        assert (placed, provider.reads, provider.asked) == (True, ["access-0"], 0)
        assert await quota_items(scene.env) == []
        assert await refusals.known(scene.env.context, scene.id) == refusals.Known()
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], 1 if refused else 0)
        await scene.tick(NOW + 2)
        assert provider.reads[-1] == ("access-1" if refused else "access-new")
        assert await scene.items() == [(True, None)]

    run(store_dsn, PRIMARY, ALICE, body)


@EVERY_LOGIN
@pytest.mark.parametrize("version", [1, 2], ids=["stored-again", "newer"])
@pytest.mark.parametrize("refused", [False, True], ids=["works", "refused"])
def test_a_401_says_nothing_about_a_login_without_a_refresh_token_that_took_its_place(
    store_dsn: str, kind: str, owner: str, version: int, refused: bool
) -> None:
    """The owner stores it while the provider reads the refused login, and this device meets it only when it fetches the
    record for the renewal. There is nothing to renew then, and that says nothing about either login: neither a need
    nor a mark is kept, and the new login is read at the next tick."""

    async def body(scene: Scene, provider: Provider) -> None:
        new = {name: value for name, value in login_of(kind, "new").items() if name != "refresh_token"}
        provider.reading = lambda: scene.store_login(new, version)
        if refused:
            provider.refused.add("access-new")
        await scene.tick(NOW)
        assert (provider.reads, provider.asked, await scene.items()) == (["access-0"], 0, [])
        assert await refusals.known(scene.env.context, scene.id) == refusals.Known()
        await scene.tick(NOW + 1)
        assert (provider.reads, provider.asked) == (["access-0", "access-new"], 0)
        assert set(await scene.causes()) == ({"token_refused"} if refused else set())
        assert ((True, None) in await scene.items()) is not refused

    run(store_dsn, kind, owner, body)


@SAME_ID
def test_a_login_is_never_renewable_with_the_record_that_took_its_place_between_the_two_reads(
    store_dsn: str, same_id: bool
) -> None:
    """The first program's primary login: its facts and its record are read from the cache one after the other, the
    second program's come with one read. Another login at the same version is cached between the two reads: the facts
    of the old one are not handed out with the new one's record."""

    async def body(scene: Scene, provider: Provider) -> None:
        provider.refused = set()
        await scene.tick(NOW)
        old, facts_of = scene.id, scene.first.facts_of
        found = await scene.first.renewable(ALICE, 1)
        assert found is not None
        assert (found[0].id, found[0].record["header"]["id"]) == (old, old)

        async def replaced(owner: str, version: int) -> Any:
            known = await facts_of(owner, version)
            await take_place(scene, same_id=same_id)
            return known

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(scene.first, "facts_of", replaced)
            assert await scene.first.renewable(ALICE, 1) is None
        assert (scene.id == old) is same_id
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]
        found = await scene.first.renewable(ALICE, 1)
        assert found is not None
        assert (found[0].id, found[0].record["header"]["id"]) == (scene.id, scene.id)

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize(
    ("kind", "api"),
    [(PRIMARY, RECORDS_API), (PROGRAM_KIND, RECORDS_API), (PROGRAM_KIND, program_records.API - 1)],
    ids=["first", "second", "second-older-hub"],
)
@pytest.mark.parametrize("answer", ["401", "403", "windows"])
def test_a_reading_is_not_sent_for_the_login_that_takes_its_place_while_it_settles(
    store_dsn: str, kind: str, api: int, answer: str
) -> None:
    """Another record at the same version is cached after the answer was compared with the cache, while the marks of the
    reading are stored: neither the reading nor its marks reach the new login. Towards an older hub the item of the
    second program names no record, and no mark is stored: there the login is replaced while it is read."""

    async def body(scene: Scene, provider: Provider) -> None:
        old, stores, marks = scene.id, refusals.settled, api == RECORDS_API
        scene.api = api
        provider.refused = {"access-0"} if answer == "401" else set()
        provider.forbidden = {"access-0"} if answer == "403" else set()
        provider.renewals.append(DENIED)

        async def replaced(context: Any, login: subscriptions.Login, now: float, **said: Any) -> None:
            if scene.id == old:
                await replace_login(scene)
                await stores(context, (scene.id, 1, None), now, refused=True)  # what the new login's own reading said
            await stores(context, login, now, **said)

        async def handler(request: httpx.Request) -> httpx.Response:
            if not marks and scene.id == old:
                await replace_login(scene)
            return provider.handler(request)

        answer_with(scene, handler)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(refusals, "settled", replaced)
            await scene.tick(NOW)
        assert scene.id != old
        assert (provider.reads, await items_without(scene, old)) == (["access-0"], [])
        assert (await refusals.known(scene.env.context, scene.id)).refused == (1 if marks else None)
        await scene.tick(NOW + 1)
        assert provider.reads == ["access-0", "access-new"]
        assert any("windows" in item for item in await items_without(scene, old))
        assert (await refusals.known(scene.env.context, scene.id)).refused is None

    run(store_dsn, kind, ALICE, body)


@PRIMARY_LOGIN
@pytest.mark.parametrize("why", ["refused", "due"])
def test_a_dead_refresh_token_is_never_removed_from_the_record_that_took_the_place_of_its_own(
    store_dsn: str, kind: str, why: str
) -> None:
    """The owner stores the same login under another record while the provider calls its refresh token dead. The new
    record keeps its tokens and is marked for its own answer alone."""
    login = login_of(kind, "0")
    if why == "due":
        login["expires_at"] = time_text(NOW + 60)

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        provider.broken = httpx.Response(400, json={"error": "invalid_grant"})
        if why == "due":  # else the second program's new login is read, and refused itself, in the same round
            provider.refused = set()

        def replace() -> None:
            del scene.hub.served[old]
            scene.id = scene.hub.add(login, owner=ALICE, kind=scene.record_kind, primary=True, version=2)

        provider.during = replace
        await scene.tick(NOW)
        assert (scene.id != old, provider.asked) == (True, 1)
        assert at_hub(scene)["header"]["version"] == 2  # not written by the device
        assert not any("need" in item for item in await items_without(scene, old))
        await scene.tick(NOW + RETRY_S)
        assert provider.asked == 2
        marked = scene.hub.opened(scene.id)
        assert (marked["relogin"], "token" in marked, "refresh_token" in marked) == ("renewal_refused", False, False)

    run(store_dsn, kind, ALICE, body, login=login)


@PRIMARY_LOGIN
def test_a_mark_refused_for_another_record_in_its_place_reads_that_record_at_once(store_dsn: str, kind: str) -> None:
    """The owner stores another login while this device writes the mark of the refused one: the hub refuses the mark,
    which is no failure. The new record is cached in the same round, keeps its version and is read with the next one."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        provider.broken = httpx.Response(400, json={"error": "invalid_grant"})
        stores = scene.env.hub.put

        def put(owner: str, stored: str, sent: Any) -> tuple[int, dict[str, Any]]:
            scene.env.hub.put = stores  # type: ignore[method-assign]
            del scene.hub.served[old]
            new = login_of(kind, "new")
            scene.id = scene.hub.add(new, owner=ALICE, kind=scene.record_kind, primary=True)
            return stores(owner, stored, sent)

        scene.env.hub.put = put  # type: ignore[method-assign,assignment]
        await scene.tick(NOW)
        assert (scene.id != old, provider.asked) == (True, 1)
        assert "relogin_failed" not in scene.env.log()
        async with scene.env.pool.connection() as conn:
            cached = await cache.login_of(conn, ALICE, scene.record_kind)
        assert cached is not None
        assert cached[:2] == (scene.id, 1)
        assert not any("need" in item for item in await items_without(scene, old))
        await scene.tick(NOW + 1)
        assert provider.reads[-1] == "access-new"
        assert at_hub(scene)["header"]["version"] == 1  # never written by the device

    run(store_dsn, kind, ALICE, body)


def test_the_wait_after_a_429_holds_for_the_login_that_took_the_place_of_the_limited_one(store_dsn: str) -> None:
    """The first program's primary login: its wait is kept per owner, the second program's per record."""

    async def body(scene: Scene, provider: Provider) -> None:
        async def limited(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": "600"})

        async def handler(request: httpx.Request) -> httpx.Response:
            return provider.handler(request)

        answer_with(scene, limited)
        await scene.tick(NOW)
        answer_with(scene, handler)
        await replace_login(scene)
        for after in range(10, 600, 30):
            await scene.tick(NOW + after)
        assert provider.reads == []
        await scene.tick(NOW + 630)
        assert provider.reads == ["access-new"]

    run(store_dsn, PRIMARY, ALICE, body)


@pytest.mark.parametrize(
    ("kind", "proof"),
    [(PRIMARY, "list-refused"), (PROGRAM_KIND, "list-refused"), (PROGRAM_KIND, "no-list")],
    ids=["first", "second", "second-older-hub"],
)
@pytest.mark.parametrize("place", ["another-login", "same-refresh-token", "marked"])
def test_a_waiting_renewal_never_goes_into_the_record_that_took_its_place(
    store_dsn: str, kind: str, proof: str, place: str
) -> None:
    """The write conflicts and the record read after it is another one: whatever that holds, it gets none of the waiting
    tokens, and the renewal, their only copy, ends only once the owner's list proves its own record gone."""

    async def body(scene: Scene, provider: Provider) -> None:
        old = scene.id
        refuse_one_write(scene)
        await scene.tick(NOW)
        assert provider.asked == 1
        stored = login_of(kind, "new" if place == "another-login" else "0")
        if place == "marked":
            stored = {name: value for name, value in stored.items() if name not in ("token", "refresh_token")}
            stored["relogin"] = "renewal_refused"
        del scene.hub.served[old]
        scene.id = scene.hub.add(stored, owner=ALICE, kind=scene.record_kind, primary=True, version=2)
        placed = at_hub(scene)
        if proof == "no-list":
            scene.api = program_records.API - 1
        else:
            scene.hub.list_refusals[ALICE] = (503, {"error": "unavailable"})
        await scene.tick(NOW + RETRY_S)
        assert "record=unproven" in scene.env.log()
        assert "pending_dropped" not in scene.env.log()
        assert (at_hub(scene), provider.asked) == (placed, 1)
        scene.api = 10
        scene.hub.list_refusals.clear()
        await scene.tick(NOW + 2 * RETRY_S)
        [dropped] = [line for line in scene.env.log().splitlines() if "pending_dropped" in line and "gone" in line]
        assert dropped.endswith("reason=gone")
        # towards an older hub a `401` starts no renewal, and the login refused there is read again with its next round
        settled_until = POLL_S if proof == "no-list" else 0
        await ticks(scene, NOW + 2 * RETRY_S + 1 + settled_until, 120)
        if place == "same-refresh-token":  # its access token is refused as well: it gets a renewal of its own
            renewed = scene.hub.opened(scene.id)
            assert (renewed["token"], renewed["refresh_token"], provider.asked) == ("access-2", "refresh-2", 2)
        else:  # a login that works, and one that waits for its owner: left as they are
            assert (at_hub(scene), provider.asked) == (placed, 1)

    run(store_dsn, kind, ALICE, body)
