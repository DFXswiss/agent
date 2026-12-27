"""U-RUN-quota (ADR-1882, "Built: the need of every login"; `quota.refusals`, `quota.renewal` step 5a): what a `401` or
a `403` of the usage endpoint already led to belongs to one version of a login, also after a restart and when the hub
takes the renewal late. One rule for every login of both programs, in the scenes of `test_passing_renewal_failures`."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from agent_runner.login import unattended
from agent_runner.quota import program_renewal, refusals
from agent_runner.quota.renewal import RENEW_BEFORE_S
from agent_runner.sessions.records import time_text

from ..credentials.identity_kit import ORG_A
from ..credentials.kit import ALICE
from ..credentials.subscription_kit import KIND, PROGRAM_KIND
from .test_need import MAILBOX
from .test_passing_renewal_failures import DAY, EVERY_LOGIN, NOW, PRIMARY, Provider, Scene, login_of, run
from .test_program_quota import quota_items

DENIED = httpx.Response(401, json={"error": "refresh_token_reused"})
RESTART = pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])


async def last_need(scene: Scene) -> str | None:
    """The cause of the need in the newest item that says something about it."""
    said = [item for item in await quota_items(scene.env) if "family" not in item]
    return said[-1]["need"]["cause"] if "need" in said[-1] else None


async def ticks(scene: Scene, start: float, seconds: int, step: int = 10) -> None:
    for after in range(0, seconds, step):
        await scene.tick(start + after)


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
@RESTART
@pytest.mark.parametrize("write", ["refused", "answer-lost"])
def test_a_renewal_the_hub_takes_late_is_the_only_one_after_a_401(
    store_dsn: str, kind: str, owner: str, restart: bool, write: str
) -> None:
    """The provider renews the login, the write at the hub fails and arrives later: a `401` for the renewed login
    settles that it is refused, without another renewal."""

    async def body(scene: Scene, provider: Provider) -> None:
        if write == "refused":
            (scene.env.hub if scene.primary else scene.hub).put_refusals.append((503, {"error": "unavailable"}))
        else:
            lose_one_answer(scene)
        provider.refused.add("access-1")
        await scene.tick(NOW)
        assert (provider.reads, provider.asked, await scene.items()) == (["access-0"], 1, [])
        if restart:
            scene.start()
        await ticks(scene, NOW + 1, 1200)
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
        await scene.tick(NOW + 1 + refusals.AGAIN_S)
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
        await scene.tick(NOW + DAY + 200)  # a running device reads the refused version again after a day only
        assert (len(provider.reads) > read, provider.asked) == (True, 1)
        assert await last_need(scene) == ("renewal_failed" if version == "same" else None)

    run(store_dsn, kind, owner, body)


@EVERY_LOGIN
@pytest.mark.parametrize("status", [401, 403])
def test_a_403_starts_no_own_login_of_the_platform(store_dsn: str, kind: str, owner: str, status: int) -> None:
    """The mailbox is there; only a further record of the first program has an own login, and only a `401` starts it."""
    started: list[str] = []

    async def body(scene: Scene, provider: Provider) -> None:
        async def login(_context: Any, item: Any) -> str:
            started.append(item.id)
            return unattended.HUMAN_CHECK

        scene.further.login = login
        provider.broken = DENIED
        if status == 403:
            provider.refused, provider.forbidden = set(), {"access-0"}
        await ticks(scene, NOW, 600, 30)
        expected = [scene.id] if (kind, status) == (KIND, 401) else []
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
        assert await scene.items() == [(True, None)]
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
