"""U-RUN-github (ADR-636, Review 2 of #636): an ordinary `github.*` operation of a task acts with the task owner's own
GitHub record only while the owner still writes in the session's workgroup. An owner removed from the organization, or
one who lost the write right on the workgroup, is nobody whose token may act: the pre-check refuses
`identity_unavailable` (`acting.OWNER_LEFT`, not held - waiting does not bring the owner back) and GitHub sees no
request with the token. Against the GitHub double and the real verified log of the rig, as `test_keeper_person.py`
does for the background work.

Red on the state before: the pre-check opened the removed owner's primary record and asked GitHub with its token.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable, _store
from agent_runner.crypto.ids import uuid7
from agent_runner.orgs.db import session as store_session

from ..credentials.kit import ALICE, github_body, make_record
from ..reconcile.rig import CERT_SEQ, DEVICE, pid
from ..sessions.kit import ORG, WG, verify_world
from .conftest import REPO, TOKEN
from .run10_kit import R10, refused, run10
from .test_keeper import MINE, SIGNED, keyed_world

BOB = pid("bob")
WG_ONE = pid("a/wg/one")


def test_an_operation_never_opens_the_token_of_an_owner_removed_from_the_organization(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=keyed_world(**{MINE: "mine\n"}))

    async def body(r: R10) -> None:
        sid = await r.session()
        env = r.ok.env
        log = env.world.orgs[ORG].log
        log.add("role", "alice", subject=BOB, role="admin")
        async with store_session(env.pool) as conn:  # her record still opens on this device
            record = make_record({**github_body(token=TOKEN), **SIGNED}, version=2, author=DEVICE)
            await _store(conn, ALICE, "github", 2, record)
        log.add("remove", "bob", subject=ALICE)
        await verify_world(env)
        before = len(r.journal())
        op = await r.run(sid, "github.list_issues", {"repo": REPO})
        assert refused(op) == "identity_unavailable"
        assert "no longer writes in this workgroup" in str(op.answer)
        assert r.journal()[before:] == []  # the token never reached GitHub

    run10(store_dsn, github, tmp_path, body, extra=SIGNED)


def test_the_owners_record_does_not_open_in_a_workgroup_the_owner_no_longer_writes_in(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """`acting.opened` against the verified log: the record is released to the workgroup, but its owner lost the write
    right there (`owner_left`), also for an operation that names itself a person's own read. (`opened_identity` and the
    refusals of the resolution: `test_identity.py`.)"""
    github = start_github(world=keyed_world(**{MINE: "mine\n"}))

    async def body(r: R10) -> None:
        await r.session()
        env = r.ok.env
        log = env.world.orgs[ORG].log
        log.add("role", "alice", subject=BOB, role="admin")
        log.add("device_assign", "alice", device=pid(DEVICE), wg=WG_ONE, platform_seq=CERT_SEQ)
        async with store_session(env.pool) as conn:
            released = github_body(token=TOKEN, released=(WG, WG_ONE))
            record = make_record({**released, **SIGNED}, version=2, author=DEVICE)
            await _store(conn, ALICE, "github", 2, record)
        await verify_world(env)
        operation = SimpleNamespace(type="github.list_issues", owner_id=ALICE, org_id=ORG, wg_id=WG_ONE)
        async with acting.opened(env.context, operation, "github") as opened:  # she still writes there
            assert opened["token"] == TOKEN
        log.add("role", "bob", subject=ALICE, role="member")
        log.add("ungrant", "bob", subject=ALICE, wg=WG_ONE)
        await verify_world(env)
        with pytest.raises(CredentialUnavailable) as left:
            async with acting.opened(env.context, operation, "github"):
                pass
        assert left.value.reason == acting.OWNER_LEFT_REASON
        # an operation that names itself a person's own read (`own_read`, whose path went with its last producer,
        # ADR-1316 P2) is no exception any more
        marked = SimpleNamespace(type="github.list_issues", owner_id=ALICE, org_id=ORG, wg_id=WG_ONE, own_read=True)
        with pytest.raises(CredentialUnavailable) as still_left:
            async with acting.opened(env.context, marked, "github"):
                pass
        assert still_left.value.reason == acting.OWNER_LEFT_REASON
        # an organization this device holds no verified log of: a state of the device, never `owner_left`
        unknown = SimpleNamespace(type="github.list_issues", owner_id=ALICE, org_id=uuid7(), wg_id=WG_ONE)
        with pytest.raises(CredentialUnavailable) as not_acting:
            async with acting.opened(env.context, unknown, "github"):
                pass
        assert not_acting.value.reason == acting.NOT_ACTING_REASON
        # a copy of the operator's account stored as her record stays exempt: no release, no write right asked
        async with store_session(env.pool) as conn:
            copy = github_body(token=TOKEN, released=())
            record = make_record({**copy, "source": "operator", **SIGNED}, version=3, author=DEVICE)
            await _store(conn, ALICE, "github", 3, record)
        async with acting.opened(env.context, operation, "github") as opened:
            assert (opened["token"], opened["source"]) == (TOKEN, "operator")

    run10(store_dsn, github, tmp_path, body, extra=SIGNED)
