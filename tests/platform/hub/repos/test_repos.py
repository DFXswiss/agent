"""U-HUB-repos (ADR-1035): the watched list of an organization (admins write, readers of the workgroup read), the
overview read with counts, totals, pull requests, tasks and changes of the rows already stored, and the live frames.
The device reader that wrote those rows is removed (ADR-1137 section 9): its routes answer `404`, and no device gets a
hint; the tests seed the stored rows directly (`stored`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.repos import store
from agent_hub.stream import publish
from tests.platform.hub.central.test_central import certificate, features, join, post
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, new_id

from .conftest import Json

SEALED = "A" * 250 + "Q"
BODY = "C" * 360


def tag(index: int) -> str:
    return f"{index:02d}" + "B" * 40 + "Q"


def watches_path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/repo-watches"


def add(desk: Desk, actor: Actor | None = None, **changes: Any) -> Any:
    body = {"id": new_id(), "wg_id": desk.scene.wg, "epoch": 1, "sealed": SEALED, **changes}
    return (actor or desk.scene.admin).browser.post(watches_path(desk), json=body)


def added(desk: Desk) -> str:
    response = add(desk)
    assert response.status_code == 200, response.text
    return str(response.json()["id"])


def reader(desk: Desk) -> Actor:
    """A valid central executor that announced the removed reader's feature, a member of the scene's org, online: what
    an older runner still looks like."""
    device, _ = desk.fleet.platform_device()
    join(desk, device)
    post(desk, certificate(desk, device))
    features(desk, device, "central.repo_overview")
    return device


def pull(index: int, **changes: Any) -> Json:
    item: Json = {
        "tag": tag(index),
        "state": "open",
        "class": "ready",
        "draft": False,
        "release": False,
        "counted": True,
        "ci": "success",
        "mergeable": "clean",
        "review": "approved",
        "epoch": 1,
        "sealed": BODY,
        "fp": tag(90 + index),
        "links": [],
    }
    item.update(changes)
    return item


SNAPSHOT: Json = {
    "private": False,
    "open_issues": 3,
    "branches": {"develop": "success", "staging": None, "main": "none"},
}


def _change(connection: Any, org: str, watch: str, now: datetime, kind: str, **fields: Any) -> None:
    connection.execute(
        "INSERT INTO hub.repo_change (id, org_id, watch_id, at, kind, tag, item_id, ref, from_value, to_value)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            new_id(),
            org,
            watch,
            now,
            kind,
            fields.get("tag"),
            fields.get("item_id"),
            fields.get("ref"),
            fields.get("before"),
            fields.get("after"),
        ),
    )


def stored(desk: Desk, watch: str, *, snapshot: Json | None = None, pulls: list[Json] | None = None) -> None:
    """The rows the removed device reader left for an entry: a snapshot (the older one superseded, a changed branch
    appended as a change) and new open pull requests (each appended as `opened`)."""
    org, now = desk.scene.org, desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        if snapshot is not None:
            branches = [snapshot["branches"][name] for name in store.BRANCHES]
            current = connection.execute(
                "SELECT id, ci_develop, ci_staging, ci_main FROM hub.repo_snapshot"
                " WHERE watch_id = %s AND superseded_at IS NULL",
                (watch,),
            ).fetchone()
            if current is not None:
                connection.execute("UPDATE hub.repo_snapshot SET superseded_at = %s WHERE id = %s", (now, current[0]))
                for name, before, after in zip(store.BRANCHES, current[1:], branches, strict=True):
                    if before != after:
                        _change(connection, org, watch, now, "branch", ref=name, before=before, after=after)
            connection.execute(
                "INSERT INTO hub.repo_snapshot (id, org_id, watch_id, at, private, open_issues, ci_develop,"
                " ci_staging, ci_main) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (new_id(), org, watch, now, snapshot["private"], snapshot["open_issues"], *branches),
            )
        for item in pulls or []:
            item_id = new_id()
            connection.execute(
                "INSERT INTO hub.repo_item (id, org_id, watch_id, tag, at, state, class, draft, release, counted, ci,"
                " mergeable, review, fp, epoch, sealed, links)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    item_id,
                    org,
                    watch,
                    item["tag"],
                    now,
                    item["state"],
                    item["class"],
                    item["draft"],
                    item["release"],
                    item["counted"],
                    item["ci"],
                    item["mergeable"],
                    item["review"],
                    item["fp"],
                    item["epoch"],
                    item["sealed"],
                    Jsonb([[link["epoch"], link["tag"]] for link in item["links"]]),
                ),
            )
            _change(connection, org, watch, now, "opened", tag=item["tag"], item_id=item_id, after=item["class"])


def overview(
    desk: Desk, *, actor: Actor | None = None, contract: bool = True, params: dict[str, str] | None = None, **query: str
) -> Any:
    query = {**query, **(params or {})}
    client = (actor or desk.scene.reader).browser
    return client.get(
        f"/v1/orgs/{desk.scene.org}/repo-overview", params=query, extensions={} if contract else NOT_CONTRACT
    )


def frames(published: publish.MemoryPublisher, name: str) -> list[Any]:
    return [item for item in published.items() if item.frame == name]


def audit_rows(desk: Desk, action: str) -> list[Json]:
    rows = desk.fleet.rows("SELECT actor_id, target_id, detail FROM hub.audit WHERE action = %s ORDER BY seq", action)
    return [{"actor_id": str(row[0]), "target_id": row[1], "detail": row[2]} for row in rows]


# -- the watched list ------------------------------------------------------------------------------------------------


def test_an_admin_adds_and_removes_and_readers_list(desk: Desk, published: publish.MemoryPublisher) -> None:
    watch = added(desk)
    rows = audit_rows(desk, "repo_watch.add")
    assert [(row["target_id"], row["actor_id"]) for row in rows] == [(watch, desk.scene.admin.id)]
    assert [item.data for item in frames(published, "repo_overview")] == [
        {"org_id": desk.scene.org, "wg_id": desk.scene.wg}
    ]
    listed = desk.scene.reader.browser.get(watches_path(desk))
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["max"] == store.WATCH_MAX
    assert [(item["id"], item["sealed"], item["read_at"]) for item in body["watches"]] == [(watch, SEALED, None)]
    # a member who is no admin cannot write, a stranger reads nothing
    assert add(desk, desk.scene.writer).status_code == 403
    assert desk.scene.stranger.browser.get(watches_path(desk)).status_code == 404
    removed = desk.scene.admin.browser.post(f"{watches_path(desk)}/{watch}/remove", json={})
    assert removed.json() == {"id": watch, "removed": True}
    assert audit_rows(desk, "repo_watch.remove")[0]["target_id"] == watch
    assert desk.scene.reader.browser.get(watches_path(desk)).json()["watches"] == []
    # the row stays (E-66), a second removal names nothing
    assert desk.fleet.rows("SELECT removed_by FROM hub.repo_watch WHERE id = %s", watch) == [
        (UUID(desk.scene.admin.id),)
    ]
    assert desk.scene.admin.browser.post(f"{watches_path(desk)}/{watch}/remove", json={}).status_code == 404
    assert desk.scene.admin.browser.post(f"{watches_path(desk)}/nope/remove", json={}).status_code == 404


def test_the_list_refuses_another_orgs_workgroup_and_too_many(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    other = desk.world.public_org()
    response = add(desk, wg_id=other.default_wg if hasattr(other, "default_wg") else new_id())
    assert response.status_code == 400
    assert response.json()["error"] == "params_invalid"
    # an epoch the workgroup does not have (as the link route refuses it): the name would open for nobody
    unknown = add(desk, epoch=9)
    assert unknown.status_code == 400
    assert unknown.json()["detail"]["pointers"] == ["/epoch"]
    short = {"id": new_id(), "wg_id": desk.scene.wg, "epoch": 1, "sealed": "short"}
    assert desk.scene.admin.browser.post(watches_path(desk), json=short, extensions=NOT_CONTRACT).status_code == 400
    # an ID that exists is a conflict (the client made it, the sealed name is bound to it)
    watch = added(desk)
    assert add(desk, id=watch).json()["error"] == "id_conflict"
    monkeypatch.setattr(store, "WATCH_MAX", 1)
    assert add(desk).json()["error"] == "quota_exceeded"


def test_a_change_of_the_list_hints_no_device(desk: Desk, published: publish.MemoryPublisher) -> None:
    """The device reader is removed (ADR-1137 section 9): a change of the list reaches only the readers' browsers, also
    while an older runner still announces the removed reader's feature."""
    reader(desk)
    watch = added(desk)
    assert [item.audience.kind for item in frames(published, "repo_overview")] == ["org"]
    published.clear()
    desk.scene.admin.browser.post(f"{watches_path(desk)}/{watch}/remove", json={})
    assert [item.audience.kind for item in frames(published, "repo_overview")] == ["org"]
    assert "repo_overview" not in publish.DEVICE_HINTS


def test_the_device_routes_are_gone(desk: Desk) -> None:
    watch, device = added(desk), reader(desk)
    client = desk.client(device)
    assert client.get("/v1/device/repo-overview", extensions=NOT_CONTRACT).status_code == 404
    found = client.post(
        f"/v1/device/repo-overview/{watch}", json={"read_at": "2026-12-12T12:00:00.000Z"}, extensions=NOT_CONTRACT
    )
    assert found.status_code == 404
    # nothing was written for the entry
    assert desk.fleet.rows("SELECT read_at, read_error, read_by FROM hub.repo_watch WHERE id = %s", watch) == [
        (None, None, None)
    ]


def test_the_stored_read_metadata_is_listed(desk: Desk) -> None:
    """The `read_*` columns the removed reader wrote stay readable on the entry (E-66)."""
    watch = added(desk)
    at = datetime.fromisoformat("2026-12-12T12:00:00+00:00")
    desk.fleet.execute(
        "UPDATE hub.repo_watch SET read_at = %s, read_error = 'github_not_connected' WHERE id = %s", at, watch
    )
    listed = desk.scene.reader.browser.get(watches_path(desk)).json()["watches"][0]
    assert (listed["read_error"], listed["read_at"]) == ("github_not_connected", "2026-12-12T12:00:00.000Z")


# -- the read ----------------------------------------------------------------------------------------------------------


def linked(desk: Desk, index: int, *, closed: bool = False, ended: bool = False) -> str:
    task, session = desk.scene.start_session()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, %s)",
            (desk.scene.wg, tag(50 + index), task, session, desk.hub.clock()),
        )
        if closed:
            connection.execute(
                "UPDATE hub.task SET state = 'closed', closed_at = %s, status = 'completed' WHERE id = %s",
                (desk.hub.clock(), task),
            )
        if ended:
            connection.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", (session,))
    return task


def test_the_overview_counts_and_lists(desk: Desk) -> None:
    watch = added(desk)
    living, closed = linked(desk, 1), linked(desk, 2, closed=True)
    pulls = [
        pull(1, links=[{"epoch": 1, "tag": tag(51)}]),
        pull(2, **{"class": "conflict", "mergeable": "conflict"}, links=[{"epoch": 1, "tag": tag(52)}]),
        pull(3, **{"class": "draft", "draft": True}),
        pull(4, **{"class": "red", "ci": "failure"}),
        pull(5, **{"class": "superseded"}),
        pull(6, **{"class": "release", "release": True, "counted": False}),
        pull(7, **{"class": "waiting", "counted": False}),
        pull(8, **{"class": "waiting", "ci": "pending"}),
    ]
    red = {**SNAPSHOT, "branches": {"develop": "success", "staging": "failure", "main": None}}
    stored(desk, watch, snapshot=red, pulls=pulls)
    found = overview(desk).json()
    counts = {"open": 6, "draft": 1, "conflict": 1, "red": 1, "ready": 1, "superseded": 1, "open_issues": 3}
    assert found["totals"] == counts
    assert found["blocked"] == 1
    (repo,) = found["repos"]
    assert (repo["counts"], repo["blocked"], repo["private"], repo["branches"]) == (
        counts,
        True,
        False,
        red["branches"],
    )
    assert "pulls" not in repo
    one = overview(desk, watch=watch, pulls="1").json()["repos"][0]["pulls"]
    assert {item["tag"] for item in one} == {tag(index) for index in (1, 2, 3, 4, 5, 7, 8)}
    tasks = {item["tag"]: item["task"] for item in one}
    assert tasks[tag(1)]["id"] == living
    assert tasks[tag(1)]["living"] is True
    assert tasks[tag(2)] == {"id": closed, "number": tasks[tag(2)]["number"], "state": "closed", "living": False}
    assert tasks[tag(3)] is None
    release = overview(desk, watch=watch, pulls="1", release="1").json()["repos"][0]["pulls"]
    assert [item["tag"] for item in release] == [tag(6)]
    # the changes after a time, with the body of the version they were seen on
    changes = overview(desk, since="2026-01-01T00:00:00.000Z").json()
    assert changes["more"] is False
    assert {item["kind"] for item in changes["changes"]} == {"opened"}
    assert all(item["sealed"] == BODY for item in changes["changes"])


def hidden_workgroup(desk: Desk) -> str:
    """A further workgroup of the scene's org that only the admin reads (no grant for writer or reader)."""
    scene = desk.scene
    wg = new_id()
    scene.draft.add("wg_create", scene.admin, wg=wg, epoch=1)
    response = scene.draft.post(scene.admin, scene.draft.wraps(scene.admin, "wg", wg, 1, [scene.admin]))
    assert response.status_code == 200, response.text
    return wg


def test_an_entry_of_a_workgroup_the_caller_does_not_read_is_left_out(desk: Desk) -> None:
    """The permission check itself (`rights.can` in `store.readable_wgs`) on a real workgroup the reader does not
    read: the reader neither lists nor counts its entry, nor reads its changes or its pull requests; an org admin, who
    reads every workgroup (ADR-058), does."""
    shown = added(desk)
    hidden = hidden_workgroup(desk)
    secret = add(desk, wg_id=hidden)
    assert secret.status_code == 200, secret.text
    watch = str(secret.json()["id"])
    stored(desk, watch, snapshot=SNAPSHOT, pulls=[pull(1)])
    stored(desk, shown, snapshot=SNAPSHOT, pulls=[pull(2)])
    listed = desk.scene.reader.browser.get(watches_path(desk)).json()["watches"]
    assert [item["id"] for item in listed] == [shown]
    seen = overview(desk).json()
    assert [item["id"] for item in seen["repos"]] == [shown]
    assert seen["totals"]["open"] == 1
    assert overview(desk, watch=watch, pulls="1").status_code == 404
    changes = overview(desk, since="2026-01-01T00:00:00.000Z").json()["changes"]
    assert {item["watch_id"] for item in changes} == {shown}
    admin = overview(desk, actor=desk.scene.admin).json()
    assert sorted(item["id"] for item in admin["repos"]) == sorted([shown, watch])
    assert admin["totals"]["open"] == 2


def test_the_overview_shows_an_unread_entry_and_hides_unreadable_ones(desk: Desk) -> None:
    added(desk)
    (repo,) = overview(desk).json()["repos"]
    assert (repo["private"], repo["branches"], repo["blocked"]) == (None, dict.fromkeys(store.BRANCHES), False)
    assert repo["counts"] == dict.fromkeys((*store.COUNTS, "open_issues"), 0)
    assert overview(desk, actor=desk.scene.stranger).status_code == 404
    assert overview(desk, watch=new_id()).status_code == 404
    assert overview(desk, watch=new_id(), since="2026-01-01T00:00:00.000Z").status_code == 404
    for name, value in (("pulls", "yes"), ("release", "2"), ("since", "now"), ("watch", "x")):
        response = overview(desk, contract=False, params={name: value})
        assert response.status_code == 400
        assert response.json()["detail"]["pointers"] == [f"/{name}"]


def test_the_changes_are_cut_at_the_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    watch = added(desk)
    # the clock writes microseconds, the answer names milliseconds: a page goes on in the answer's time
    desk.hub.clock.advance(0.0003)
    stored(desk, watch, snapshot=SNAPSHOT, pulls=[pull(1), pull(2), pull(3)])
    stored(desk, watch, snapshot={**SNAPSHOT, "branches": {**SNAPSHOT["branches"], "main": "failure"}})
    monkeypatch.setattr(store, "CHANGES_MAX", 2)
    found = overview(desk, since="2026-01-01T00:00:00.000Z", watch=watch).json()
    assert (len(found["changes"]), found["more"]) == (2, True)
    # the three changes of the first report share one time: the next page goes on after the last change it got
    last = found["changes"][-1]
    rest = overview(desk, since=last["at"], after=last["id"], watch=watch).json()
    ids = [item["id"] for item in found["changes"] + rest["changes"]]
    assert len(ids) == 4
    assert len(set(ids)) == 4
    assert rest["more"] is False
    for bad in ({"after": "x", "since": last["at"]}, {"after": last["id"]}):
        response = overview(desk, contract=False, params=bad)
        assert response.status_code == 400
    monkeypatch.setattr(store, "CHANGES_MAX", 10)
    branch = [item for item in overview(desk, since="2026-01-01T00:00:00.000Z").json()["changes"] if "branch" in item]
    assert branch == [
        {
            "id": branch[0]["id"],
            "watch_id": watch,
            "at": branch[0]["at"],
            "kind": "branch",
            "from": "none",
            "to": "failure",
            "branch": "main",
        }
    ]


def test_store_helpers_without_entries(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        assert store._counts(connection, []) == {}
        assert store._snapshots(connection, []) == {}
        assert store._tasks(connection, UUID(desk.scene.wg), []) == {}
        org = UUID(desk.scene.org)
        assert store.changes(connection, org, UUID(desk.scene.reader.id), desk.hub.clock()) == {
            "changes": [],
            "more": False,
        }
