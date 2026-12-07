"""U-RUN-github (ADR-070, ADR-089, ADR-636): the branch keeper and the moved-target check act with the task owner's
records only while the owner still writes in the session's workgroup (`credentials.acting.writing_owner`); an owner
removed from the organization, or one who lost the write right on the workgroup, is nobody - no round, no personal
connection, and a notice of the platform is stored without a person (`still_acting` for the person of the last turn,
here the owner as well). Against the GitHub double and the real verified log of the rig.

Red on the state before: in both cases the keeper merged the base with that person's token and signing key, moved the
pull request's branch and stored its notice with that person as the acting user.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.credentials.cache import _store
from agent_runner.crypto.ids import uuid7
from agent_runner.github import keeper, moved_target
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records

from ..credentials.kit import ALICE, github_body, make_record
from ..reconcile.rig import CERT_SEQ, DEVICE, pid
from ..sessions.kit import ORG, verify_world
from .conftest import TOKEN
from .run10_kit import R10, run10
from .test_keeper import MINE, SIGNED, THEIRS, guest, item, keyed_world, ready
from .test_merge_base import advance, repo

BOB = pid("bob")
WG_ONE = pid("a/wg/one")


@pytest.mark.parametrize("lost", ["organization", "workgroup"])
def test_the_keeper_acts_for_nobody_once_the_person_no_longer_writes_in_the_workgroup(
    store_dsn: str, start_github: Any, tmp_path: Path, lost: str
) -> None:
    github = start_github(world=keyed_world(**{MINE: "mine\n"}))
    head = repo(github).refs["refs/heads/feature"]
    advance(github, "main", {**THEIRS, "docs/new.md": "new\n"})  # the base took the branch's migration number
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        env = r.ok.env
        log = env.world.orgs[ORG].log
        log.add("role", "alice", subject=BOB, role="admin")
        if lost == "organization":
            async with store_session(env.pool) as conn:  # her record still opens on this device
                record = make_record({**github_body(token=TOKEN), **SIGNED}, version=2, author=DEVICE)
                await _store(conn, ALICE, "github", 2, record)
            log.add("remove", "bob", subject=ALICE)
        else:
            log.add("device_assign", "alice", device=pid(DEVICE), wg=WG_ONE, platform_seq=CERT_SEQ)
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET wg_id = %s WHERE id = %s", (WG_ONE, sid))
            log.add("role", "bob", subject=ALICE, role="member")
            log.add("ungrant", "bob", subject=ALICE, wg=WG_ONE)
        await verify_world(env)
        async with env.pool.connection() as conn:
            assert await acting.turn_actor(conn, sid) == ALICE  # remembered from her last turn
        with pytest.raises(keeper.Skip, match="owner_gone"):
            await keeper.keep(deliverer, item(sid))
        assert repo(github).refs["refs/heads/feature"] == head  # the branch did not move
        async with env.pool.connection() as conn:
            session = await records.get(conn, sid)
        assert session is not None
        assert await moved_target._github(deliverer, session, [item(sid)]) == (moved_target.UNKNOWN, "")
        notice = uuid7()
        assert await keeper.notify(deliverer, sid, notice, "text")
        async with env.pool.connection() as conn:
            cur = await conn.execute("SELECT prompt_id::text, actor_id, cause FROM runner.platform_prompt")
            assert await cur.fetchall() == [(notice, None, keeper.CAUSE)]

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


def test_the_keeper_uses_no_connection_once_the_task_owner_no_longer_writes_in_the_workgroup(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-628: the round resolves the task owner's identities, so the owner must still write in the workgroup as well;
    another writer as the person of the last turn does not carry the owner's connection (`owner_gone`)."""
    github = start_github(world=keyed_world(**{MINE: "mine\n"}))
    head = repo(github).refs["refs/heads/feature"]
    advance(github, "main", {**THEIRS, "docs/new.md": "new\n"})
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await ready(r)
        env = r.ok.env
        log = env.world.orgs[ORG].log
        log.add("role", "alice", subject=BOB, role="admin")
        async with store_session(env.pool) as conn:  # the owner's record still opens on this device
            record = make_record({**github_body(token=TOKEN), **SIGNED}, version=2, author=DEVICE)
            await _store(conn, ALICE, "github", 2, record)
        log.add("remove", "bob", subject=ALICE)
        await verify_world(env)
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET turn_actor = %s WHERE id = %s", (BOB, sid))
            assert await acting.turn_actor(conn, sid) == BOB  # a writer who still writes gave the last instruction
        with pytest.raises(keeper.Skip, match="owner_gone"):
            await keeper.keep(deliverer, item(sid))
        assert repo(github).refs["refs/heads/feature"] == head  # the branch did not move
        async with env.pool.connection() as conn:
            session = await records.get(conn, sid)
        assert session is not None
        calls = len(github.journal())
        # the moved-target check reads with the keeper's identity: it cannot say, and asks GitHub nothing
        assert await moved_target._github(deliverer, session, [item(sid)]) == (moved_target.UNKNOWN, "")
        assert len(github.journal()) == calls

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)
