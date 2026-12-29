"""U-HUB-workflowruns (ADR-3800, amendment of 2026-12-29; `agent_hub.workflowruns.releasebranches`): the release
branches are an organization's setting - read by every member, written by an admin, audited with the names before and
after, never written by a session -, and every branch is one while the organization has none. That check H4d of a re-run
reads it is tested in `tests/platform/hub/operations/test_rerun.py`.

Red on the old state: the names were a constant of the code, so a change needed a deploy and nobody saw who made it."""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.workflowruns import releasebranches
from tests.platform.hub.automerge.test_merge_orders import admin_session_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene

START = ["main", "master", "staging"]
JOINED = "main,master,staging"


def path_of(checkpoints: Checkpoints) -> str:
    return f"/v1/orgs/{checkpoints.scene.org}/release-branches"


def read(checkpoints: Checkpoints, actor: Any = None) -> tuple[int, Any]:
    return error((actor or checkpoints.scene.reader).browser.get(path_of(checkpoints)))


def put(checkpoints: Checkpoints, names: Any, actor: Any = None, *, refused: bool = False) -> tuple[int, Any]:
    client = (actor or checkpoints.scene.admin).browser
    extensions = NOT_CONTRACT if refused else {}
    return error(client.put(path_of(checkpoints), json={"branches": names}, extensions=extensions))


def audited(checkpoints: Checkpoints) -> list[tuple[str, Any]]:
    rows = checkpoints.outbox.desk.rows(
        "SELECT actor_id::text, detail FROM hub.audit WHERE action = %s ORDER BY seq", releasebranches.AUDIT
    )
    return [(str(actor), detail) for actor, detail in rows]


def kept(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    query = "SELECT count(*) FROM hub.row_history WHERE table_name = 'org_release_branches'"
    return checkpoints.outbox.desk.rows(query)


def without(database: HubDatabase, org: object) -> None:
    """No row, as an older hub leaves an organization it creates; the writer has no right to delete one."""
    with database.connect(database.owner_role, autocommit=True) as owner:
        owner.execute("DELETE FROM hub.org_release_branches WHERE org_id = %s", (org,))


def test_an_admin_saves_the_list_every_member_reads_it_and_a_change_is_audited_and_kept(
    checkpoints: Checkpoints,
) -> None:
    admin = str(checkpoints.scene.admin.id)
    status, start = read(checkpoints)
    assert (status, start["branches"], start["set_by"]) == (200, START, None)
    status, answer = put(checkpoints, ["trunk", "Main", "release-train/EU"])
    assert (status, answer["branches"]) == (200, ["main", "release-train/eu", "trunk"])
    assert answer["set_by"] == admin
    for actor in (checkpoints.scene.reader, checkpoints.scene.writer, checkpoints.scene.admin):
        assert read(checkpoints, actor) == (200, answer)
    assert audited(checkpoints) == [(admin, {"before": JOINED, "after": "main,release-train/eu,trunk"})]
    assert kept(checkpoints) == [(1,)]
    # the same names in another order and case: nothing written
    assert put(checkpoints, ["MAIN", "trunk", "release-train/eu"]) == (200, answer)
    assert (len(audited(checkpoints)), kept(checkpoints)) == (1, [(1,)])
    status, answer = put(checkpoints, [])
    assert (status, answer["branches"]) == (200, [])
    assert audited(checkpoints)[-1] == (admin, {"before": "main,release-train/eu,trunk", "after": ""})


def test_only_an_admin_writes_a_stranger_reads_nothing_and_a_session_only_reads(checkpoints: Checkpoints) -> None:
    who = checkpoints.scene
    for actor in (who.writer, who.reader):
        assert put(checkpoints, ["trunk"], actor, refused=True)[0] == 403
    assert put(checkpoints, ["trunk"], who.stranger, refused=True)[0] in (403, 404)
    assert error(who.stranger.browser.get(path_of(checkpoints), extensions=NOT_CONTRACT))[0] == 404
    _task, session = scene(checkpoints)
    agent = admin_session_agent(checkpoints, session)  # the admin's own session
    assert error(agent.get(path_of(checkpoints)))[0] == 200
    refused = error(agent.put(path_of(checkpoints), json={"branches": []}))
    assert refused == (403, {"error": "mode_needs_instruction"})
    assert (read(checkpoints)[1]["branches"], audited(checkpoints)) == (START, [])


@pytest.mark.parametrize(
    ("names", "code", "pointer"),
    [
        (["main", "trunk", "Main"], "params_invalid", "/branches/2"),
        ([f"{index}" * 90 for index in range(3)], "params_invalid", "/branches"),
        ([f"b{index}" for index in range(11)], "request_invalid", None),
        (["my branch"], "request_invalid", None),
        (["a,b"], "request_invalid", None),
        ([""], "request_invalid", None),
        (["b" * 101], "request_invalid", None),
        (None, "request_invalid", None),
    ],
)
def test_a_list_that_cannot_hold_is_refused(
    checkpoints: Checkpoints, names: Any, code: str, pointer: str | None
) -> None:
    status, body = put(checkpoints, names, refused=True)
    assert (status, body["error"]) == (400, code)
    if pointer is not None:
        assert body["detail"] == {"pointers": [pointer]}
    assert (read(checkpoints)[1]["branches"], audited(checkpoints)) == (START, [])


def test_the_longest_list_is_saved_and_audited(checkpoints: Checkpoints) -> None:
    names = [f"{index}" * 24 for index in range(9)] + ["x" * 31]
    assert len(",".join(names)) == releasebranches.JOINED_MAX
    assert put(checkpoints, names)[0] == 200
    assert audited(checkpoints)[-1][1]["after"] == ",".join(names)


def test_without_a_row_every_branch_is_held_until_an_admin_saves(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    without(migrated_db, desk.org)
    assert read(checkpoints) == (200, {"branches": None, "set_by": None, "set_at": None})
    with desk.hub.pool.connection() as connection:
        assert releasebranches.held(connection, desk.org, "develop")
    assert put(checkpoints, START)[1]["branches"] == START
    assert audited(checkpoints) == [(admin, {"before": None, "after": JOINED})]
    with desk.hub.pool.connection() as connection:
        assert not releasebranches.held(connection, desk.org, "develop")
        assert releasebranches.held(connection, desk.org, "STAGING")


@pytest.mark.parametrize("second", [["main"], ["trunk"]])
def test_two_first_saves_at_once_follow_each_other(
    checkpoints: Checkpoints, migrated_db: HubDatabase, second: list[str]
) -> None:
    """No row is there to lock: the second save waits for the first one's commit, reads its row and is audited as a
    change of it; with the same names it changes and audits nothing."""
    desk, admin = checkpoints.outbox.desk, UUID(str(checkpoints.scene.admin.id))
    pool, org, now = desk.hub.pool, UUID(str(desk.org)), desk.hub.clock()
    without(migrated_db, org)
    ended: list[BaseException | None] = []
    pids: list[int] = []

    def later() -> None:
        try:
            with pool.connection() as connection, connection.transaction():
                pids.append(connection.info.backend_pid)
                releasebranches.put(connection, org, admin, second, now=now)
            ended.append(None)
        except BaseException as found:
            ended.append(found)

    def waits() -> bool:
        return bool(pids) and bool(desk.rows("SELECT cardinality(pg_blocking_pids(%s)) > 0", pids[0])[0][0])

    thread = threading.Thread(target=later, name="second-first-save")
    with pool.connection() as connection, connection.transaction():
        releasebranches.put(connection, org, admin, ["main"], now=now)
        thread.start()
        end = time.monotonic() + 10
        while not waits() and thread.is_alive() and time.monotonic() < end:
            time.sleep(0.01)
        assert waits(), ended
    thread.join(10)
    assert ended == [None]
    assert read(checkpoints)[1]["branches"] == second
    details = [detail for _actor, detail in audited(checkpoints)]
    changed = [{"before": "main", "after": "trunk"}] if second == ["trunk"] else []
    assert details == [{"before": None, "after": "main"}, *changed]


def test_a_save_under_a_held_audit_lock_is_stored_and_its_audit_row_waits_for_its_place(
    checkpoints: Checkpoints,
) -> None:
    """Another writer holds the global audit lock: the save answers and is committed with its row beside the chain, and
    the hub's sweep appends exactly that row once the lock is free."""
    desk, admin = checkpoints.outbox.desk, str(checkpoints.scene.admin.id)
    waiting = "SELECT count(*) FROM hub.audit_read_wait WHERE action = %s AND chained_seq IS NULL"
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert put(checkpoints, ["trunk"])[0] == 200
        assert desk.rows("SELECT branches FROM hub.org_release_branches WHERE org_id = %s", desk.org) == [(["trunk"],)]
        assert (audited(checkpoints), desk.rows(waiting, releasebranches.AUDIT)) == ([], [(1,)])
    readwait.chain_all(desk.hub.pool)
    assert audited(checkpoints) == [(admin, {"before": JOINED, "after": "trunk"})]
    assert desk.rows(waiting, releasebranches.AUDIT) == [(0,)]
