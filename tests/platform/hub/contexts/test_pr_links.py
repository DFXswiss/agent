"""U-HUB-contexts (pull-request links): the opaque tags of ADR-072 section 8 and the pull-request index of ADR-084
section 1 - sealed bodies, a person's link by address and its removal, the device's link replacing a person's, the
list of a workgroup or task with its cursor, the rights (also of the user's agent, ADR-056) and the audit rows; the
outcome on every row and the counts on the task row (contracts/changes/PR-LINKS.md)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import store as automerge
from agent_hub.contexts import store, watch
from agent_hub.crypto import context
from agent_hub.crypto.encoding import b64u_encode, format_time, parse_time
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import (
    DEFAULT_AUTO_MERGE,
    NO_AUTO_MERGE,
    NO_REASONS,
    NOT_CONTRACT,
    WK,
    Checkpoints,
    error,
    link_pass,
    merge_account,
    shown_now,
    stored_states,
    tied,
    waits,
)
from tests.platform.hub.kept import history
from tests.platform.hub.orders import both_orders
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

TAG = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 17)
OTHER = context.pr_link_tag(context.pr_link_key(WK), "example-org/example-repo", 18)
OLD = timedelta(hours=store.STALE_HOURS, seconds=1)
"""The age of a pull request just older than a day."""
OPEN = {"outcome": None, "outcome_at": None}
"""The outcome of a link nothing was reported for (contracts/changes/PR-LINKS.md)."""


def unread(at: str) -> dict[str, Any]:
    """The state of a link made at `at` before the job looked at it (contracts/changes/PULLS-LINK-STATES.md)."""
    state = {"state": "unknown", "state_reason": "not_tied", "age": None, "stale": False}
    return {**state, "opened_at": at, "opened_known": False}


def post(checkpoints: Checkpoints, session: str, device: Actor | None = None, **changes: Any) -> tuple[int, Any]:
    body = {"session_id": session, "epoch": 1, "tag": TAG, **changes}
    return error(checkpoints.client(device).post("/v1/device/pr-links", json=body))


def test_a_pull_request_leads_to_its_task(checkpoints: Checkpoints) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    task, session = checkpoints.outbox.session()
    path = f"/v1/workgroups/{scene.wg}/pr-links/1/{TAG}"
    assert error(scene.writer.browser.get(path)) == (404, {"error": "not_found"})
    at = format_time(hub.clock())
    assert post(checkpoints, session) == (200, {"replayed": False})
    hub.clock.advance(5)
    assert post(checkpoints, session) == (200, {"replayed": True})
    # one row of its own for the registration; the repeat changed nothing (ADR-063: the generic row)
    linked = audit_rows(checkpoints.outbox.desk, "session.pr_linked")
    assert [(row[0], row[2], row[3]) for row in linked] == [("device", TAG, {"epoch": 1})]
    # `watch`: the merge state the platform keeps (ADR-608), null before the first report
    found: dict[str, Any] = {
        "task_id": task,
        "session_id": session,
        "linked_by": None,
        "sealed": None,
        "created_at": at,
        **OPEN,
    }
    found["watch"] = None
    found["untold"] = None  # ADR-608 amendment 2026-12-12: within the bound
    found["obligation"] = None  # ADR-1153 decision 8: no merge left anything open
    found.update(unread(at))
    assert error(scene.writer.browser.get(path)) == (200, found)  # nobody looked at it yet: no `auto_merge`
    shown_now(checkpoints)
    found["auto_merge"] = DEFAULT_AUTO_MERGE  # every link is a candidate by default (owner decision of 2026-12-14)
    for client in (scene.writer.browser, scene.reader.browser, agent_client(hub, UUID(scene.reader.id))):
        assert error(client.get(path)) == (200, found)
    for client in (scene.stranger.browser, agent_client(hub, UUID(scene.stranger.id))):
        assert client.get(path).status_code in (403, 404)
    # the first task keeps the tag
    _task, second = checkpoints.outbox.session()
    assert post(checkpoints, second) == (409, {"error": "id_conflict"})
    assert error(scene.writer.browser.get(path)) == (200, found)
    assert post(checkpoints, second, tag=OTHER) == (200, {"replayed": False})


def test_refused_registrations(checkpoints: Checkpoints) -> None:
    _task, session = checkpoints.outbox.session()
    assert post(checkpoints, new_id()) == (404, {"error": "not_found"})
    assert post(checkpoints, session, checkpoints.scene.other_device) == (403, {"error": "forbidden"})
    _task, outside = checkpoints.scene.start_session(wg=checkpoints.scene.draft.default_wg)
    assert post(checkpoints, outside) == (403, {"error": "forbidden"})
    assert post(checkpoints, session, epoch=2) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/epoch"]}},
    )
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.pr_link") == [(0,)]


@pytest.mark.parametrize(("epoch", "tag"), [("0", TAG), ("2147483648", TAG), ("x", TAG), ("1", "short"), ("2", TAG)])
def test_a_malformed_or_unknown_path_names_nothing(checkpoints: Checkpoints, epoch: str, tag: str) -> None:
    _task, session = checkpoints.outbox.session()
    assert post(checkpoints, session) == (200, {"replayed": False})
    path = f"/v1/workgroups/{checkpoints.scene.wg}/pr-links/{epoch}/{tag}"
    found = checkpoints.scene.writer.browser.get(path, extensions=NOT_CONTRACT)
    assert error(found) == (404, {"error": "not_found"})


# --- ADR-084 section 1: the pull-request index ---------------------------------------------------------------------

BODY_KEY = context.pr_link_body_key(WK)


def sealed(task: str, origin: str, *, tag: str = TAG, epoch: int = 1, wg: str | None = None) -> str:
    """A real sealed body (the hub only checks its form)."""
    return context.seal_pr_link(
        BODY_KEY,
        wg_id=wg or "01930033-0000-7000-8000-000000000003",
        epoch=epoch,
        tag=tag,
        task_id=task,
        origin=origin,
        repo="Example-Org/Example-Repo",
        number=17 if tag == TAG else 18,
    )


def links(checkpoints: Checkpoints) -> str:
    return f"/v1/workgroups/{checkpoints.scene.wg}/pr-links"


def owner(checkpoints: Checkpoints, task: str) -> str:
    """Who opened `task` (`hub.task.owner_id`): the responsible person of its links while nobody else is set."""
    return str(checkpoints.outbox.desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])


def link(checkpoints: Checkpoints, task: str, client: Any = None, **changes: Any) -> tuple[int, Any]:
    scene = checkpoints.scene
    body = {"epoch": 1, "tag": TAG, "sealed": sealed(task, f"user:{scene.writer.id}"), "task_id": task, **changes}
    return error((client or scene.writer.browser).post(links(checkpoints), json=body))


def test_a_device_link_carries_its_sealed_body_and_is_listed(checkpoints: Checkpoints) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    task, session = checkpoints.outbox.session()
    body = sealed(task, f"device:{session}")
    at = format_time(hub.clock())
    assert post(checkpoints, session, sealed=body) == (200, {"replayed": False})
    row = {
        "epoch": 1,
        "tag": TAG,
        "sealed": body,
        "task_id": task,
        "session_id": session,
        "linked_by": None,
        "created_at": at,
        "watch": None,
        "untold": None,
        "auto_merge": DEFAULT_AUTO_MERGE,
        **OPEN,
    }
    single = {key: value for key, value in row.items() if key not in ("epoch", "tag")}
    shown_now(checkpoints)
    # the single read names what a merge left open too (ADR-1153 decision 8), null without an obligation
    assert error(scene.reader.browser.get(f"{links(checkpoints)}/1/{TAG}")) == (
        200,
        {**single, "obligation": None, **unread(at)},
    )
    # the list adds the link's own responsible person (PR-AGE-RESPONSIBLE), and the hub's responsible person
    # (PR-STALE-BY-PERSON) once the job looked at the link; the single read does not
    listed = {**row, **unread(at), "assignee_id": None}
    for client in (scene.reader.browser, agent_client(hub, UUID(scene.reader.id))):
        # `titles`: the listed task has no title event yet (PR-LIST-OPEN)
        assert error(client.get(links(checkpoints))) == (
            200,
            # the list adds what a merge left open (ADR-1153), null for a link without an obligation
            {"items": [{**listed, "obligation": None}], "next_cursor": None, "titles": {task: None}},
        )
    for client in (scene.stranger.browser, agent_client(hub, UUID(scene.stranger.id))):
        assert error(client.get(links(checkpoints))) == (404, {"error": "not_found"})
    # a body that is not of the sealed form is refused at its pointer, as an older hub refuses the field
    malformed = {"session_id": session, "epoch": 1, "tag": OTHER, "sealed": "AAAA"}
    refused = checkpoints.client().post("/v1/device/pr-links", json=malformed, extensions=NOT_CONTRACT)
    assert error(refused) == (400, {"error": "request_invalid", "detail": {"pointers": ["/sealed"]}})


def test_a_device_of_the_workgroup_reads_one_link(checkpoints: Checkpoints) -> None:
    """CI-02 (spec 16 section 18.6): any device assigned to the workgroup reads one link by its tag - the CI controller
    of one device attributes a pull request a session of another device created; another workgroup names nothing."""
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    task, session = checkpoints.outbox.session()
    body = sealed(task, f"device:{session}")
    at = format_time(hub.clock())
    assert post(checkpoints, session, sealed=body) == (200, {"replayed": False})
    path = f"/v1/device/pr-links/{scene.wg}/1/{TAG}"
    single = {"task_id": task, "session_id": session, "linked_by": None, "sealed": body, "created_at": at, **OPEN}
    for device in (None, scene.other_device):  # `opened_as`: no row says yet how the session came to the pull request
        assert error(checkpoints.client(device).get(path)) == (
            200,
            {**single, "opened_as": None, "opened_as_by_id": True},
        )
    assert error(checkpoints.client(scene.other_device).get(f"/v1/device/pr-links/{scene.wg}/1/{OTHER}")) == (
        404,
        {"error": "not_found"},
    )
    assert link(checkpoints, task, tag=OTHER, sealed=sealed(task, f"user:{scene.writer.id}", tag=OTHER))[0] == 201
    person = error(checkpoints.client(scene.other_device).get(f"/v1/device/pr-links/{scene.wg}/1/{OTHER}"))
    assert (person[0], person[1]["session_id"], person[1]["linked_by"]) == (200, None, scene.writer.id)
    assert person[1]["opened_as"] is None
    for wg in (scene.draft.default_wg, new_id()):  # a workgroup the device is not assigned to names nothing
        assert error(checkpoints.client().get(f"/v1/device/pr-links/{wg}/1/{TAG}")) == (404, {"error": "not_found"})
    for epoch, tag in (("0", TAG), ("2147483648", TAG), ("x", TAG), ("1", "short")):
        found = checkpoints.client().get(f"/v1/device/pr-links/{scene.wg}/{epoch}/{tag}", extensions=NOT_CONTRACT)
        assert error(found) == (404, {"error": "not_found"})


def test_the_registering_session_reseals_its_link(checkpoints: Checkpoints) -> None:
    """CI-02: a replay by the session that registered the link replaces only its sealed body; another session of the
    task, or no body, changes nothing. The case: the session adopted the pull request (it did not create it), and a
    runner from before CI-02 sealed that link without the adopted mark; the updated runner registers it once more,
    now marked adopted. (A session that created the pull request never registers an adoption of it: its runner settles
    such an operation without a registration, `contexts.store.settle_own_adoptions`.)"""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    first = sealed(task, f"device:{session}")  # sealed before CI-02, without the adopted mark
    assert post(checkpoints, session, sealed=first) == (200, {"replayed": False})
    adopted = context.seal_pr_link(
        BODY_KEY,
        wg_id=scene.wg,
        epoch=1,
        tag=TAG,
        task_id=task,
        origin=f"device:{session}",
        repo="Example-Org/Example-Repo",
        number=17,
        adopted=True,
    )
    path = f"/v1/device/pr-links/{scene.wg}/1/{TAG}"
    before = error(checkpoints.client().get(path))[1]
    assert post(checkpoints, session, sealed=adopted) == (200, {"replayed": True})
    after = error(checkpoints.client().get(path))[1]
    assert after == {**before, "sealed": adopted}  # only the body changed
    assert post(checkpoints, session) == (200, {"replayed": True})  # no body: kept
    assert post(checkpoints, session, sealed=adopted) == (200, {"replayed": True})  # the same body: unchanged
    # another session of the same task on this device (a subagent) cannot replace the body
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    assert post(checkpoints, child, sealed=first) == (200, {"replayed": True})
    assert error(checkpoints.client().get(path))[1]["sealed"] == adopted
    assert len(audit_rows(desk, "session.pr_linked")) == 1
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, "session.pr_resealed")] == [
        ("device", TAG, {"epoch": 1})
    ]


def test_a_person_links_a_pull_request_by_its_address(checkpoints: Checkpoints) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    at = format_time(hub.clock())
    body = sealed(task, f"user:{scene.writer.id}")
    row = {
        "epoch": 1,
        "tag": TAG,
        "sealed": body,
        "task_id": task,
        "session_id": None,
        "linked_by": scene.writer.id,
        "created_at": at,
        **OPEN,
        # PR-STALE-BY-PERSON: the link's responsible person, the task's opener here
        "person_id": owner(checkpoints, task),
    }
    assert link(checkpoints, task, sealed=body) == (201, {"created": True, "link": row})
    hub.clock.advance(5)
    # the same tag again - by anybody, for any task - shows the existing link and moves nothing
    other_task, _ = checkpoints.outbox.session()
    assert link(checkpoints, other_task) == (200, {"created": False, "link": row})
    assert [(r[0], r[2], r[3]) for r in audit_rows(desk, "pr.linked")] == [
        ("user", TAG, {"epoch": 1, "replaced": False})
    ]
    assert error(scene.reader.browser.get(f"{links(checkpoints)}/1/{TAG}"))[1]["linked_by"] == scene.writer.id
    # the user's agent may link like its user (ADR-056)
    agent = agent_client(hub, UUID(scene.writer.id))
    assert (
        link(checkpoints, task, agent, tag=OTHER, sealed=sealed(task, f"user:{scene.writer.id}", tag=OTHER))[0] == 201
    )


def test_refused_person_links(checkpoints: Checkpoints) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    task, _session = checkpoints.outbox.session()
    assert link(checkpoints, task, scene.reader.browser) == (403, {"error": "forbidden"})
    assert link(checkpoints, task, agent_client(checkpoints.outbox.hub, UUID(scene.reader.id))) == (
        403,
        {"error": "forbidden"},
    )
    # a write on a workgroup the caller cannot write is refused as such (`rights.require(write=True)`)
    assert link(checkpoints, task, scene.stranger.browser) == (403, {"error": "forbidden"})
    unknown = f"/v1/workgroups/{new_id()}/pr-links"
    assert error(
        scene.writer.browser.post(
            unknown, json={"epoch": 1, "tag": TAG, "sealed": sealed(task, "user:" + scene.writer.id), "task_id": task}
        )
    ) == (404, {"error": "not_found"})
    invalid_task = (400, {"error": "request_invalid", "detail": {"pointers": ["/task_id"]}})
    assert link(checkpoints, new_id()) == invalid_task
    outside, _ = scene.start_session(wg=scene.draft.default_wg)
    assert link(checkpoints, outside) == invalid_task
    assert link(checkpoints, task, epoch=2) == (400, {"error": "epoch_stale"})
    # after a rotation only the new epoch takes a person's link; the device may still name an older one
    desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('wg', %s, 2, %s)",
        scene.wg,
        checkpoints.outbox.hub.clock(),
    )
    assert link(checkpoints, task) == (400, {"error": "epoch_stale"})
    body = {"epoch": 2, "tag": TAG, "sealed": None, "task_id": task}
    refused = scene.writer.browser.post(links(checkpoints), json=body, extensions=NOT_CONTRACT)
    assert error(refused) == (400, {"error": "request_invalid", "detail": {"pointers": ["/sealed"]}})
    assert desk.rows("SELECT count(*) FROM hub.pr_link") == [(0,)]
    assert link(checkpoints, task, epoch=2)[0] == 201


def test_the_device_link_replaces_a_persons_link(checkpoints: Checkpoints) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    linked_task, _ = checkpoints.outbox.session()
    assert link(checkpoints, linked_task)[0] == 201
    hub.clock.advance(5)
    task, session = checkpoints.outbox.session()
    at = format_time(hub.clock())
    body = sealed(task, f"device:{session}")
    assert post(checkpoints, session, sealed=body) == (200, {"replayed": False})
    single: dict[str, Any] = {
        "task_id": task,
        "session_id": session,
        "linked_by": None,
        "sealed": body,
        "created_at": at,
        **OPEN,
    }
    single["watch"] = None
    single["untold"] = None
    single["auto_merge"] = DEFAULT_AUTO_MERGE
    single["obligation"] = None  # ADR-1153 decision 8
    single.update(unread(format_time(hub.clock() - timedelta(seconds=5))))  # the first link's time until the next pass
    shown_now(checkpoints)
    assert error(scene.writer.browser.get(f"{links(checkpoints)}/1/{TAG}")) == (200, single)
    assert [(r[0], r[1], r[2], r[3]) for r in audit_rows(desk, "pr.linked")][1:] == [
        ("device", UUID(checkpoints.outbox.device.id), TAG, {"epoch": 1, "replaced": True})
    ]
    assert audit_rows(desk, "session.pr_linked") == []
    # from now on it is a device link: replayed for its task, refused for another, never removed by a person
    assert post(checkpoints, session) == (200, {"replayed": True})
    assert post(checkpoints, checkpoints.outbox.session()[1]) == (409, {"error": "id_conflict"})
    assert error(scene.writer.browser.delete(f"{links(checkpoints)}/1/{TAG}")) == (409, {"error": "id_conflict"})
    # rule E-66: the person's link the device link replaced (its task, its person) is kept in row_history
    [(op, _key, old, kind, sel)] = history(hub.pool, "pr_link")
    assert (op, old["task_id"], old["linked_by"], old["session_id"], kind, sel) == (
        "update",
        linked_task,
        scene.writer.id,
        None,
        "wg",
        scene.wg,
    )


def test_a_person_removes_a_persons_link(checkpoints: Checkpoints) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    task, _ = checkpoints.outbox.session()
    assert link(checkpoints, task)[0] == 201
    path = f"{links(checkpoints)}/1/{TAG}"
    assert error(scene.reader.browser.delete(path)) == (403, {"error": "forbidden"})
    assert error(scene.stranger.browser.delete(path)) == (403, {"error": "forbidden"})
    assert error(agent_client(hub, UUID(scene.writer.id)).delete(path)) == (200, {"deleted": True})
    assert [(r[0], r[2], r[3]) for r in audit_rows(desk, "pr.unlinked")] == [("user", TAG, {"epoch": 1})]
    assert error(scene.writer.browser.delete(path)) == (404, {"error": "not_found"})
    # rule E-66: the removed link is kept in row_history; the reads treat it as gone (404 above)
    [(op, key, old, kind, sel)] = history(hub.pool, "pr_link", "delete")
    assert (op, key["tag"], old["task_id"], kind, sel) == ("delete", TAG, task, "wg", scene.wg)
    for epoch, tag in (("0", TAG), ("2147483648", TAG), ("1", "short")):
        found = scene.writer.browser.delete(f"{links(checkpoints)}/{epoch}/{tag}", extensions=NOT_CONTRACT)
        assert error(found) == (404, {"error": "not_found"})


def test_the_list_pages_newest_first_and_filters_by_task(checkpoints: Checkpoints) -> None:
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    first, session = checkpoints.outbox.session()
    second, _ = checkpoints.outbox.session()
    tags = [context.pr_link_tag(context.pr_link_key(WK), "o/r", number) for number in range(1, 5)]
    assert post(checkpoints, session, tag=tags[0]) == (200, {"replayed": False})
    for tag, task in ((tags[1], second), (tags[2], first), (tags[3], second)):
        hub.clock.advance(1)
        assert link(checkpoints, task, tag=tag)[0] == 201
    hub.clock.advance(1)
    # two links at the same moment are ordered by epoch, then tag (descending, byte order)
    assert link(checkpoints, first, tag=OTHER)[0] == 201
    same = [OTHER, TAG]
    assert link(checkpoints, first)[0] == 201
    ordered = sorted(same, reverse=True) + tags[:0:-1] + tags[:1]
    seen: list[str] = []
    cursor = None
    while True:
        query = {"limit": "2"} if cursor is None else {"limit": "2", "cursor": cursor}
        status, page = error(scene.reader.browser.get(links(checkpoints), params=query))
        assert status == 200
        seen += [item["tag"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert seen == ordered
    status, page = error(scene.reader.browser.get(links(checkpoints), params={"task": second}))
    assert (status, [item["tag"] for item in page["items"]]) == (200, [tags[3], tags[1]])
    status, page = error(scene.reader.browser.get(links(checkpoints), params={"task": second, "limit": "1"}))
    rest = scene.reader.browser.get(links(checkpoints), params={"task": second, "cursor": page["next_cursor"]})
    assert [item["tag"] for item in rest.json()["items"]] == [tags[1]]
    # LISTS-VIEWS-TIMES: the links of a task in both orders, whose cursors belong to the task
    found = both_orders(
        scene.reader.browser,
        links(checkpoints),
        "items",
        cursor="cursor",
        following="next_cursor",
        beside={"task": second},
        task=first,
    )
    assert [item["tag"] for item in found] == [*sorted(same, reverse=True), tags[2], tags[0]]
    # the cursor of the older order names a place alone, so the list of another task goes on behind it
    for order in [{}, {"sort": "newest"}]:
        query = {"task": first, "limit": "3", **order}
        page = scene.reader.browser.get(links(checkpoints), params=query).json()
        assert page["items"][-1]["tag"] == tags[2]
        other = {"task": second, "cursor": page["next_cursor"], **order}
        status, rest_of_other = error(scene.reader.browser.get(links(checkpoints), params=other))
        assert (status, [item["tag"] for item in rest_of_other["items"]]) == (200, [tags[1]])


def test_the_open_list_holds_only_the_links_the_hub_keeps_as_open(checkpoints: Checkpoints) -> None:
    """`state=open`: the links whose pull request the hub holds as open and nobody reported as ended - a link without a
    report, a clean, a conflicting and a checking one; one with an outcome and one the watch read merged or closed go.
    The open list pages with its cursor and filters by task like the full list, and every row carries its `watch`."""
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    first, _ = checkpoints.outbox.session()
    second, _ = checkpoints.outbox.session()
    kinds = ["none", "clean", "conflict", "checking", "outcome", "merged", "closed"]
    tags = {kind: context.pr_link_tag(context.pr_link_key(WK), "o/r", number) for number, kind in enumerate(kinds, 1)}
    for kind in kinds:
        hub.clock.advance(1)
        task = second if kind in ("clean", "outcome") else first
        body = sealed(task, f"user:{scene.writer.id}", tag=tags[kind])
        assert link(checkpoints, task, tag=tags[kind], sealed=body)[0] == 201
    for kind in ("clean", "conflict", "checking", "merged", "closed"):
        conflict = "A" * 43 if kind == "conflict" else None
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
            " conflict_since) VALUES (%s, 1, %s, %s, %s, now(), now(), %s)",
            scene.wg,
            tags[kind],
            kind,
            conflict,
            conflict and hub.clock(),
        )
    desk.execute(
        "UPDATE hub.pr_link SET linked_by = NULL, session_id = %s, outcome = 'merged', outcome_at = now(),"
        " outcome_seen_at = now() WHERE tag = %s",
        new_id(),
        tags["outcome"],
    )
    stored_states(checkpoints)
    every = error(scene.reader.browser.get(links(checkpoints), extensions=NOT_CONTRACT))[1]["items"]
    assert len(every) == len(kinds)
    status, page = error(scene.reader.browser.get(links(checkpoints), params={"state": "open"}))
    assert status == 200
    open_tags = [tags[kind] for kind in ("checking", "conflict", "clean", "none")]
    assert [item["tag"] for item in page["items"]] == open_tags
    assert [item["watch"] and item["watch"]["state"] for item in page["items"]] == [
        "checking",
        "conflict",
        "clean",
        None,
    ]
    seen: list[str] = []
    cursor = None
    while True:
        query = {"state": "open", "limit": "1", **({"cursor": cursor} if cursor else {})}
        found = error(scene.reader.browser.get(links(checkpoints), params=query))[1]
        seen += [item["tag"] for item in found["items"]]
        cursor = found["next_cursor"]
        if cursor is None:
            break
    assert seen == open_tags
    by_task = error(scene.reader.browser.get(links(checkpoints), params={"state": "open", "task": second}))[1]
    assert [item["tag"] for item in by_task["items"]] == [tags["clean"]]
    assert error(scene.stranger.browser.get(links(checkpoints), params={"state": "open"}))[0] == 404


def far_cursor(at_digits: int, epoch_digits: int) -> str:
    """A cursor of the right form whose moment and epoch are numbers of so many digits."""
    return b64u_encode(f'{{"at":{"9" * at_digits},"epoch":{"9" * epoch_digits},"tag":"x"}}'.encode())


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"task": "x"}, "/task"),
        ({"cursor": "a+b"}, "/cursor"),
        ({"cursor": "x"}, "/cursor"),  # not b64u
        ({"cursor": "eyJ"}, "/cursor"),  # not JSON
        ({"cursor": "W10"}, "/cursor"),  # [] instead of an object
        ({"cursor": "e30"}, "/cursor"),  # {} without the keys
        ({"cursor": "eyJhdCI6MSwiZXBvY2giOiIxIiwidGFnIjoieCJ9"}, "/cursor"),  # a text epoch
        ({"cursor": "eyJhdCI6MSwiZXBvY2giOjEsInRhZyI6MX0"}, "/cursor"),  # a number tag
        ({"cursor": "eyJ0YWciOiJ4IiwiZXBvY2giOjEsImF0IjoxfQ"}, "/cursor"),  # not canonical
        ({"cursor": "eyJhdCI6OTk5OTk5OTk5OTk5OTk5OTk5LCJlcG9jaCI6MSwidGFnIjoieCJ9"}, "/cursor"),  # out of range
        ({"cursor": ""}, "/cursor"),
        ({"cursor": far_cursor(150, 1)}, "/cursor"),  # a moment beyond every date
        ({"cursor": far_cursor(1, 150)}, "/cursor"),  # an epoch no column holds
        ({"cursor": far_cursor(400, 1)}, "/cursor"),  # longer than any cursor
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "201"}, None),
        ({"limit": "1" * 4301}, None),
        ({"state": "merged"}, "/state"),
        ({"state": "OPEN"}, "/state"),
    ],
)
def test_malformed_list_queries_are_refused(
    checkpoints: Checkpoints, query: dict[str, str], pointer: str | None
) -> None:
    found = checkpoints.scene.reader.browser.get(links(checkpoints), params=query, extensions=NOT_CONTRACT)
    detail = {} if pointer is None else {"detail": {"pointers": [pointer]}}
    assert error(found) == (400, {"error": "request_invalid", **detail})


# --- PR-LINKS: the outcome on every link row and the links of a task on its row ------------------------------------

FIXTURES = Path(__file__).resolve().parents[4] / "contracts/fixtures/api"
SHARED = FIXTURES / "workgroup-pr-links.response/valid/outcomes.json"
COUNTS = FIXTURES / "task-get.response/valid/pr-links.json"


def test_the_hub_produces_the_shared_fixture_of_outcomes(checkpoints: Checkpoints) -> None:
    """The links of one task with what became of them (contracts/changes/PR-LINKS.md): the hub serves the stored
    outcome and its time on every row - list, one tag (browser and device) - and the counts on the task row; the web
    client (`web/tests/ui/pull-outcomes.test.tsx`) renders and the tool (`tests/platform/tool/test_pulls.py`) prints
    the same fixture."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    shared = json.loads(SHARED.read_text())
    task, session = checkpoints.outbox.session()
    names = {
        shared["items"][0]["task_id"]: task,
        shared["items"][0]["session_id"]: session,
        shared["items"][3]["linked_by"]: scene.writer.id,
    }
    for item in shared["items"]:
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at, outcome,"
            " outcome_at, outcome_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            scene.wg,
            item["epoch"],
            item["tag"],
            task,
            item["session_id"] and session,
            item["linked_by"] and scene.writer.id,
            item["sealed"],
            parse_time(item["created_at"]),
            item["outcome"],
            None if item["outcome_at"] is None else parse_time(item["outcome_at"]),
            None if item["outcome_at"] is None else parse_time(item["outcome_at"]),
        )
    expected = [{key: names.get(value, value) for key, value in item.items()} for item in shared["items"]]
    # the list and the browser's single read add `watch` (ADR-608), null without a report of the conflict watch, and
    # `auto_merge` (ADR-695 section 10 point 7)
    # (an open link waits for the merge account by default, owner decision of 2026-12-14; an ended one shows nothing)
    watched = [
        {
            **item,
            "watch": None,
            "untold": None,
            "auto_merge": DEFAULT_AUTO_MERGE if item["outcome"] is None else NO_AUTO_MERGE,
        }
        for item in expected
    ]
    # the list adds the link's own responsible person (PR-AGE-RESPONSIBLE) and the stored state, here of links the job
    # has not looked at yet, so without `person_id`; the shared fixture keeps the form without them, which the clients
    # read as an older hub's
    shown_now(checkpoints)
    listed = [
        {
            **item,
            "obligation": None,  # the list adds `obligation` (ADR-1153)
            "assignee_id": None,
            **unread(item["created_at"]),
        }
        for item in watched
    ]
    status, page = error(scene.reader.browser.get(links(checkpoints), params={"task": task}))
    assert (status, page) == (200, {"items": listed, "next_cursor": None, "titles": {task: None}})
    merged = {key: value for key, value in expected[0].items() if key not in ("epoch", "tag")}
    found = error(scene.reader.browser.get(f"{links(checkpoints)}/1/{expected[0]['tag']}"))
    # the browser's single read adds `obligation` too (ADR-1153 decision 8); the device's read does not
    facts = {"watch": None, "untold": None, "auto_merge": NO_AUTO_MERGE, "obligation": None}
    assert found == (200, {**merged, **facts, **unread(merged["created_at"])})
    device = error(checkpoints.client().get(f"/v1/device/pr-links/{scene.wg}/1/{expected[0]['tag']}"))
    assert device == (200, {**merged, "opened_as": None, "opened_as_by_id": True})
    row = error(scene.reader.browser.get(f"/v1/tasks/{task}"))[1]["task"]
    counts = json.loads(COUNTS.read_text())["task"]
    assert (row["pr_links"], row["pr_open"]) == (counts["pr_links"], counts["pr_open"]) == (4, 2)
    # a task without links names none
    other, _ = checkpoints.outbox.session()
    row = error(scene.reader.browser.get(f"/v1/tasks/{other}"))[1]["task"]
    assert (row["pr_links"], row["pr_open"]) == (0, 0)


def test_exactly_one_origin_per_row(checkpoints: Checkpoints) -> None:
    import psycopg  # noqa: PLC0415

    task, session = checkpoints.outbox.session()
    insert = (
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, created_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, now())"
    )
    scene = checkpoints.scene
    for session_id, linked_by in ((None, None), (session, scene.writer.id)):
        with pytest.raises(psycopg.errors.CheckViolation):
            checkpoints.outbox.desk.execute(insert, scene.wg, TAG, task, session_id, linked_by)
    with pytest.raises(psycopg.errors.CheckViolation):
        checkpoints.outbox.desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at)"
            " VALUES (%s, 1, %s, %s, %s, 'short', now())",
            scene.wg,
            TAG,
            task,
            session,
        )


# --- PR-AGE-RESPONSIBLE: the age, the counts of every open link and the responsible person of a link ---------------


def test_the_open_list_counts_every_open_link_and_marks_the_old_ones(checkpoints: Checkpoints) -> None:
    """The first page of a workgroup's open list carries `counts` over every open link, not only the page's (the
    owner's order of 2026-12-14: no "of the loaded ones"; each link here is its own pull request - one linked under
    several key epochs counts its counted link only, `test_pr_link_same.py`); every row of a list carries `stale`,
    older than 24 hours by the hub's clock, and a figure agrees with the rows it counts. A later page, a task's list
    and the list of every link carry no `counts`."""
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    task, _ = checkpoints.outbox.session()
    # a workgroup without an open link counts zeros
    empty = error(scene.reader.browser.get(links(checkpoints), params={"state": "open"}))
    assert empty == (
        200,
        {
            "items": [],
            "next_cursor": None,
            "titles": {},
            "counts": {
                **dict.fromkeys(("open", "conflict", "untold", "waiting", "stale", "unknown", "obligation"), 0),
                "unknown_reasons": NO_REASONS,
            },
            "stale_people": [],
            # the open links per person of the one page (the test hub has every feature on, PULLS-ONE-PAGE)
            "open_people": [],
        },
    )
    tags = [context.pr_link_tag(context.pr_link_key(WK), "o/r", number) for number in range(1, 5)]
    old, conflict, fresh, ended = tags
    for tag in tags:
        assert link(checkpoints, task, tag=tag, sealed=sealed(task, f"user:{scene.writer.id}", tag=tag))[0] == 201
        hub.clock.advance(1)  # one second between the links: their order
    # `old` and `ended` are made just over 24 hours older (a day of the hub's clock would end the browser session of the
    # test); `ended` is merged, so it is never flagged as old (Review 2)
    for tag in (old, ended):
        desk.execute("UPDATE hub.pr_link SET created_at = created_at - %s WHERE tag = %s", OLD, tag)
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
        " conflict_since) VALUES (%s, 1, %s, 'conflict', %s, now(), now(), now())",
        scene.wg,
        conflict,
        "A" * 43,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'merged', now(), now())",
        scene.wg,
        ended,
    )
    stored_states(checkpoints)
    every: list[dict[str, Any]] = []
    cursor = None
    while True:
        query = {"state": "open", "limit": "1", **({"cursor": cursor} if cursor else {})}
        status, page = error(scene.reader.browser.get(links(checkpoints), params=query))
        assert status == 200
        if cursor is None:
            first = page
        else:
            assert "counts" not in page  # only the first page counts
        every += page["items"]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert [item["tag"] for item in every] == [fresh, conflict, old]
    assert {item["tag"]: item["stale"] for item in every} == {fresh: False, conflict: False, old: True}
    assert first["counts"] == {
        "open": 3,
        "conflict": 1,
        "untold": sum(1 for item in every if item["untold"] is not None),
        "waiting": 0,  # the workgroup names no merge account, so the hub can act on none of them
        "stale": 1,
        "unknown": 0,
        "unknown_reasons": NO_REASONS,
        "obligation": 0,
    }
    assert first["stale_people"] == [{"person_id": owner(checkpoints, task), "count": 1}]
    assert len(first["items"]) == 1  # the page holds one row, the figures count all three
    for query in ({"state": "open", "task": task}, {}):
        found = error(scene.reader.browser.get(links(checkpoints), params=query))[1]
        assert "counts" not in found
        assert "stale_people" not in found
        assert all(isinstance(item["stale"], bool) and "assignee_id" in item for item in found["items"])
    # the list of every link (as a task's list) holds the merged one too: old, but not flagged
    found = error(scene.reader.browser.get(links(checkpoints), params={"task": task}))[1]["items"]
    assert {item["tag"]: item["stale"] for item in found} == {fresh: False, conflict: False, old: True, ended: False}


def test_the_counts_are_the_rules_of_the_rows_over_every_open_link(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any]
) -> None:
    """The stored figures (`agent_hub.contexts.linkstates`) are exactly what the reads of the watch, untold and
    auto-merge facts of a row give over every open link: each kind of link counted or not (a conflict told and untold, a
    link read or reported long ago or never, a fresh one; wanted by its setting or by its task's mode, with a stored
    `waiting`, `merging`, `merged`, `stopped` or none; the default (`inherit`, the task's mode off), with a stored
    `waiting` the classes decided, unread or not decided by them; `off`;
    ended, merged by the watch, of a closed task) - in a workgroup switched on with a valid merge account. `waiting`
    counts only a link the hub can act on: a stored reason other than that it knows no pull request, or has not read
    it."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    moded, moded_session = checkpoints.outbox.session()
    closed, closed_session = checkpoints.outbox.session()
    desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
        " VALUES (%s, 'auto_merge', 1, 'on', %s, 'web', now(), %s)",
        moded,
        scene.writer.id,
        scene.writer.id,
    )
    # the merge account: a GitHub record of the organization enabled for the workgroup, and the workgroup switched on
    merge_account(checkpoints)
    # the rows below are aged by the database's time, so the hub's clock is set to it
    clock = checkpoints.outbox.hub.clock
    clock.advance((datetime.now(UTC) - clock()).total_seconds())
    stopped = ("stopped", False, None)
    kinds = [
        # (task, session, created, watch state, checked, conflict since, told, outcome, setting,
        #  stored state as (state, classed, reason) or None)
        (task, session, "2 days", "clean", "2 days", None, False, None, None, None),
        (task, session, "2 days", "conflict", "2 days", "2 days", False, None, "on", ("waiting", False, None)),
        (task, session, "2 days", "conflict", "2 days", "2 days", True, None, None, None),
        (task, session, "2 days", None, None, None, False, None, "on", None),
        (task, session, "1 second", "clean", "1 second", None, False, None, None, ("waiting", False, None)),
        (task, session, "1 second", "checking", "1 hour", None, False, None, "off", None),
        (task, session, "2 days", "merged", "2 days", None, False, None, "on", ("merged", False, None)),
        (task, session, "2 days", None, None, None, False, "closed", "on", None),
        (moded, moded_session, "3 hours", "clean", "1 second", None, False, None, None, None),
        (moded, moded_session, "2 days", "conflict", "1 hour", "1 hour", False, None, "inherit", stopped),
        (closed, closed_session, "2 days", "conflict", "2 days", "2 days", False, None, "on", None),
        # the default (inherit, the task's mode off) with a stored `waiting` the classes decided, the same unread, the
        # same not decided by the classes: all three show `waiting`
        (task, session, "1 second", "clean", "1 second", None, False, None, None, ("waiting", True, "checks")),
        (task, session, "1 second", "clean", "1 second", None, False, None, None, ("waiting", True, "unread")),
        (task, session, "1 second", "clean", "1 second", None, False, None, None, ("waiting", False, "checks")),
        # a wanted link whose attempt's outcome is pending: `merging`, not waiting
        (task, session, "1 second", "clean", "1 second", None, False, None, "on", ("merging", False, None)),
    ]
    for number, kind in enumerate(kinds):
        owner_task, owner_session, created, state, checked, since, told, outcome, setting, stored = kind
        tag = f"c{number:041d}A"
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
            " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, now() - %s::interval, %s::text,"
            " CASE WHEN %s::text IS NOT NULL THEN now() END, CASE WHEN %s::text IS NOT NULL THEN now() END)",
            scene.wg,
            tag,
            owner_task,
            owner_session,
            created,
            outcome,
            outcome,
            outcome,
        )
        if state is not None:
            key = "A" * 43 if state == "conflict" else None
            desk.execute(
                "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
                " conflict_since, told_key, told_at, told_session_id) VALUES (%s, 1, %s, %s, %s,"
                " now() - %s::interval, now(), now() - %s::interval, %s, CASE WHEN %s::boolean THEN now() END, %s)",
                scene.wg,
                tag,
                state,
                key,
                checked,
                since,
                key if told else None,
                told,
                owner_session if told else None,
            )
        if setting is not None:
            desk.execute(
                "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
                " VALUES (%s, 1, %s, %s, '{}', %s, now())",
                scene.wg,
                tag,
                setting,
                scene.writer.id,
            )
        if stored is not None:
            state_of, classed, reason = stored
            merging = state_of == "merging"  # an attempt with its keys (`auto_merge_state_attempt`)
            desk.execute(
                "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt,"
                " refusals, updated_at, classed) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, 0, now(), %s)",
                scene.wg,
                tag,
                state_of,
                reason,
                "H" * 42 + "A" if merging else None,
                "F" * 42 + "Q" if merging else None,
                new_id() if merging else None,
                classed,
            )
    # closed as the store closes a task: `closed_at` with the state (the check `task_check` of hub.task, 0001_hub.sql),
    # the status follows by the trigger `task_status` (0044_captured_tasks.sql)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", closed)
    for number in range(len(kinds)):
        if number not in (6, 7):  # every link that goes on is tied to an open pull request of the hub's reader
            tied(checkpoints, f"c{number:041d}A", opened=10 * 86400 if kinds[number][2] == "2 days" else 60)
    link_pass(checkpoints)
    now, wg = checkpoints.outbox.hub.clock(), UUID(scene.wg)
    every = [
        (row[0], row[1])
        for row in owner.execute(
            "SELECT epoch, tag FROM hub.pr_link_state WHERE wg_id = %s AND state = 'open' AND counted", (wg,)
        ).fetchall()
    ]
    kept = watch.watches(owner, wg, every, now=now)
    untold = watch.untold(
        owner, wg, every, now=now, online_seconds=checkpoints.outbox.hub.app.state.hub.config.device_online_seconds
    )
    merges = automerge.views(owner, wg, every)
    old = {f"c{number:041d}A" for number, kind in enumerate(kinds) if kind[2] == "2 days"}
    read = {
        "open": len(every),
        "conflict": sum(1 for key in every if (kept.get(key) or {}).get("state") == "conflict"),
        "untold": sum(1 for key in every if key in untold),
        "waiting": sum(1 for key in every if waits({"auto_merge": merges[key]})),
        "stale": sum(1 for key in every if key[1] in old),
    }
    # every figure counts some links and leaves others out, so a rule of the job that differs changes a figure:
    # untold 0 (read long ago), 1 (conflict), 3 (never reported), 5 (checking an hour ago), 9 (the mode's task) - not
    # the told conflict, the fresh ones or the closed task's; waiting those with a stored `waiting` and a reason the hub
    # can act on: 11 and 13 (`checks`), 12 (`unread`)
    assert read == {"open": 13, "conflict": 4, "untold": 5, "waiting": 3, "stale": 6}
    figures = store.counts(owner, wg, store.Choice(state="open"))
    assert {name: figures[name] for name in read} == read
    # and each row stores exactly what these reads give, so it never contradicts the figure it is counted in
    stored_rows = store.states(owner, wg, every)
    for place in every:
        assert {name: stored_rows[place][name] for name in ("watch", "untold", "auto_merge")} == {
            "watch": kept.get(place),
            "untold": untold.get(place),
            "auto_merge": merges[place],
        }


def assignee(checkpoints: Checkpoints, value: str | None, client: Any = None, tag: str = TAG) -> tuple[int, Any]:
    path = f"{links(checkpoints)}/1/{tag}/assignee"
    return error((client or checkpoints.scene.writer.browser).put(path, json={"assignee_id": value}))


def test_a_member_sets_the_responsible_person_of_a_link(checkpoints: Checkpoints) -> None:
    """`PUT .../pr-links/{epoch}/{tag}/assignee` (`task:write`, the right a task's person is changed with): an active
    user member of the organization, or null for the responsible person of the task; audited `pr.assignee`, the same
    value again changes nothing; the list shows it. The value before a change stays in `row_history` (E-66)."""
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    assert post(checkpoints, session) == (200, {"replayed": False})  # also a device's link has a person

    def listed() -> Any:
        return error(scene.reader.browser.get(links(checkpoints)))[1]["items"][0]["assignee_id"]

    def answer(person: str | None) -> tuple[int, dict[str, Any]]:
        # PR-STALE-BY-PERSON: the answer names the link's responsible person now (the task's without one)
        return 200, {"assignee_id": person, "person_id": person or owner(checkpoints, task)}

    assert listed() is None
    assert assignee(checkpoints, scene.reader.id) == answer(scene.reader.id)
    assert listed() == scene.reader.id
    assert assignee(checkpoints, scene.reader.id) == answer(scene.reader.id)  # unchanged
    # the user's agent may set it like its user (ADR-056)
    assert assignee(checkpoints, scene.writer.id, agent_client(hub, UUID(scene.writer.id))) == answer(scene.writer.id)
    assert assignee(checkpoints, None) == answer(None)
    assert listed() is None
    assert [(r[0], r[2], r[3]) for r in audit_rows(desk, "pr.assignee")] == [
        ("user", TAG, {"epoch": 1, "assignee_id": scene.reader.id}),
        ("user", TAG, {"epoch": 1, "assignee_id": scene.writer.id}),
        ("user", TAG, {"epoch": 1, "assignee_id": None}),
    ]
    updates = [old["assignee_id"] for op, _key, old, _kind, _sel in history(hub.pool, "pr_link") if op == "update"]
    assert updates == [None, scene.reader.id, scene.writer.id]


def test_refused_responsible_persons(checkpoints: Checkpoints) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    task, _ = checkpoints.outbox.session()
    assert link(checkpoints, task)[0] == 201
    # a reader may not change it, nor may a stranger (a write on a known workgroup is refused as such)
    for client in (scene.reader.browser, scene.stranger.browser):
        assert assignee(checkpoints, scene.writer.id, client) == (403, {"error": "forbidden"})
    # not a member of the organization, or no user at all
    invalid = (400, {"error": "request_invalid", "detail": {"pointers": ["/assignee_id"]}})
    assert assignee(checkpoints, scene.stranger.id) == invalid
    assert assignee(checkpoints, new_id()) == invalid
    assert assignee(checkpoints, scene.writer.id, tag=OTHER) == (404, {"error": "not_found"})
    for epoch, tag in (("0", TAG), ("2147483648", TAG), ("1", "short")):
        path = f"{links(checkpoints)}/{epoch}/{tag}/assignee"
        found = scene.writer.browser.put(path, json={"assignee_id": None}, extensions=NOT_CONTRACT)
        assert error(found) == (404, {"error": "not_found"})
    malformed = scene.writer.browser.put(
        f"{links(checkpoints)}/1/{TAG}/assignee", json={"assignee_id": "x"}, extensions=NOT_CONTRACT
    )
    assert error(malformed)[0] == 400
    assert audit_rows(desk, "pr.assignee") == []
    assert desk.rows("SELECT assignee_id FROM hub.pr_link") == [(None,)]
