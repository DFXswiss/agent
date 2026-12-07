"""U-RUN-credentials (ADR-070, ADR-089, ADR-096): the person a continuation or background GitHub work of the platform
acts for is kept only while the verified log gives that person `wg:write` on the session's workgroup, or the person is
a support person while the workgroup is released to support with `write` (`credentials.acting.still_acting`)."""

from __future__ import annotations

from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.orgs.book import book_for

from ..queries.kit import ALICE, BOB, CAROL, WG_ONE, RKit, run
from ..reconcile.rig import Rig, pid


def test_only_a_person_who_still_writes_in_the_workgroup_is_kept(rig: Rig) -> None:
    sam = pid("sam")

    async def body(k: RKit) -> None:
        await k.pull()
        sid = await k.session(1, wg=WG_ONE)
        context = k.env.context

        async def still(person: str | None, session: str = sid) -> str | None:
            async with k.env.pool.connection() as conn:
                return await acting.still_acting(context, conn, session, person)

        assert await still(CAROL) == CAROL  # write on the session's workgroup
        assert await still(BOB) is None  # read only
        assert await still(ALICE) == ALICE  # the admin who created the workgroup writes in it (04-crypto.md, wg_create)
        assert await still(None) is None
        assert await still(CAROL, uuid7()) is None  # no such session
        async with k.env.pool.connection() as conn:  # an organization without a verified log on this device
            assert not await acting._writes(context, conn, uuid7(), WG_ONE, CAROL)
        # a support person writes only while the workgroup is released to support with write (ADR-096)
        k.env.world.platform.add("user_certify", user=sam, pub=v.pub("sam"))
        k.env.world.platform.add("role_grant", subject=sam, role="support")
        await k.extend()
        assert await still(sam) is None
        await k.extend(lambda log: log.add("support_grant", "alice", wg=WG_ONE, access="read"))
        assert await still(sam) is None
        await k.extend(lambda log: log.add("support_grant", "alice", wg=WG_ONE, access="write"))
        assert await still(sam) == sam
        # carol loses the write right: nobody acts for her any more
        await k.extend(lambda log: log.add("ungrant", "alice", subject=CAROL, wg=WG_ONE))
        assert await still(CAROL) is None
        # as an admin she reads the workgroup again, but an admin writes in it only with explicit access (ADR-058)
        await k.extend(lambda log: log.add("role", "alice", subject=CAROL, role="admin"))
        assert await still(CAROL) is None
        # a session of an organization this device does not act in: no verified log, nobody
        async with k.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET org_id = %s WHERE id = %s", (uuid7(), sid))
        assert await still(sam) is None

    run(rig, body)


def test_a_check_before_the_first_load_reads_the_stored_copies(rig: Rig) -> None:
    """A continuation handed over before anything else of the daemon loaded the verified logs keeps a person who still
    writes in the workgroup: the check loads the stored copies itself."""

    async def body(k: RKit) -> None:
        await k.pull()
        sid = await k.session(1, wg=WG_ONE)
        book = book_for(k.env.context)
        book.loaded, book.logs = False, {}  # a daemon that has not loaded its stored copies yet
        async with k.env.pool.connection() as conn:
            assert await acting.still_acting(k.env.context, conn, sid, CAROL) == CAROL
        assert book.loaded

    run(rig, body)
