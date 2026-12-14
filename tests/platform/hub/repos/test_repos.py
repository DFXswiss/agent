"""U-HUB-repos (ADR-1035): the watched list of an organization (admins write, readers of the workgroup read), the reader
the hub chooses (the online valid central executor with the smallest ID that announced `central.repo_overview` and is
a member of the organization), its reports (versions only on a change, the older one kept, every change appended),
the overview read with counts, totals, pull requests, tasks and changes, and the live frames."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.repos import store
from agent_hub.stream import publish
from tests.platform.hub.central.test_central import certificate, features, join, post, root_public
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
    """A valid central executor that announced the overview, a member of the scene's org, online."""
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


def report(desk: Desk, device: Actor, watch: str, **body: Any) -> Any:
    return desk.client(device).post(
        f"/v1/device/repo-overview/{watch}", json={"read_at": "2026-12-12T12:00:00.000Z", **body}
    )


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


def test_an_added_entry_hints_the_reader(desk: Desk, published: publish.MemoryPublisher) -> None:
    device = reader(desk)
    watch = added(desk)
    assert [item.audience.id for item in frames(published, "repo_overview") if item.audience.kind == "device"] == [
        UUID(device.id)
    ]
    published.clear()
    desk.scene.admin.browser.post(f"{watches_path(desk)}/{watch}/remove", json={})
    assert [item.audience.kind for item in frames(published, "repo_overview")] == ["org", "device"]


# -- the reader --------------------------------------------------------------------------------------------------------


def test_only_the_reader_gets_the_entries(desk: Desk) -> None:
    watch = added(desk)
    first, _ = desk.fleet.platform_device()
    assert desk.client(first).get("/v1/device/repo-overview").json() == {
        "entries": [],
        "refresh_s": store.REFRESH_S,
        "live_refresh_s": store.LIVE_REFRESH_S,
        "min_interval_s": store.MIN_INTERVAL_S,
    }
    device = reader(desk)
    found = desk.client(device).get("/v1/device/repo-overview").json()["entries"]
    assert found == [
        {
            "watch_id": watch,
            "org_id": desk.scene.org,
            "wg_id": desk.scene.wg,
            "epoch": 1,
            "sealed": SEALED,
            "added_by": desk.scene.admin.id,
            "open": [],
        }
    ]
    # the open pull requests the hub holds come with the entry, an ended one does not
    report(desk, device, watch, pulls=[pull(1), pull(2)])
    report(desk, device, watch, pulls=[pull(2, state="closed")])
    found = desk.client(device).get("/v1/device/repo-overview").json()["entries"]
    assert found[0]["open"] == [{"tag": tag(1), "epoch": 1, "sealed": BODY}]
    # a device of an organization is refused, an offline reader is none
    assert desk.client(desk.scene.device).get("/v1/device/repo-overview").status_code == 403
    desk.fleet.execute(
        "UPDATE hub.device_presence SET last_heartbeat_at = %s WHERE device_id = %s",
        desk.hub.clock() - timedelta(hours=1),
        device.id,
    )
    assert desk.client(device).get("/v1/device/repo-overview").json()["entries"] == []
    with desk.hub.pool.connection() as connection:
        assert store.reader_of(connection, UUID(desk.scene.org), root_public(), desk.hub.clock(), 30) is None


def test_no_central_executor_means_no_reader(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        assert store.reader_of(connection, UUID(desk.scene.org), root_public(), desk.hub.clock(), 30) is None


# -- the report --------------------------------------------------------------------------------------------------------


def test_a_report_keeps_versions_only_on_a_change(desk: Desk, published: publish.MemoryPublisher) -> None:
    watch, device = added(desk), reader(desk)
    published.clear()
    first = report(
        desk, device, watch, snapshot=SNAPSHOT, pulls=[pull(1), pull(2, **{"class": "draft", "draft": True})]
    )
    assert first.json() == {"changed": True}
    assert [item.data for item in frames(published, "repo_overview")] == [
        {"org_id": desk.scene.org, "wg_id": desk.scene.wg}
    ]
    published.clear()
    again = report(
        desk, device, watch, snapshot=SNAPSHOT, pulls=[pull(1), pull(2, **{"class": "draft", "draft": True})]
    )
    assert again.json() == {"changed": False}
    assert frames(published, "repo_overview") == []
    # a class change, a merge and a branch that turned red
    red = {**SNAPSHOT, "branches": {**SNAPSHOT["branches"], "develop": "failure"}}
    changed = report(
        desk, device, watch, snapshot=red, pulls=[pull(1, **{"class": "red", "ci": "failure"}), pull(2, state="merged")]
    )
    assert changed.json() == {"changed": True}
    kinds = desk.fleet.rows("SELECT kind, tag, ref, from_value, to_value FROM hub.repo_change ORDER BY at, id")
    assert sorted(kinds, key=str) == sorted(
        [
            ("opened", tag(1), None, None, "ready"),
            ("opened", tag(2), None, None, "draft"),
            ("class", tag(1), None, "ready", "red"),
            ("merged", tag(2), None, None, "ready"),
            ("branch", None, "develop", "success", "failure"),
        ],
        key=str,
    )
    # every version stays, the older ones superseded
    assert desk.fleet.rows("SELECT count(*), count(superseded_at) FROM hub.repo_item") == [(4, 2)]
    assert desk.fleet.rows("SELECT count(*), count(superseded_at) FROM hub.repo_snapshot") == [(2, 1)]
    # a new content (`fp`) or state without a new class is a version without a change of its own
    assert report(desk, device, watch, pulls=[pull(1, **{"class": "red", "ci": "failure", "fp": tag(80)})]).json() == {
        "changed": True
    }
    assert desk.fleet.rows("SELECT count(*) FROM hub.repo_change") == [(5,)]
    # the end of a pull request the hub never held open is nothing to tell
    assert report(desk, device, watch, pulls=[pull(3, state="closed")]).json() == {"changed": False}
    # new link tags alone (a key rotation) are a version too, so the pull request keeps its task; the same tags in
    # another order are none
    links = [{"epoch": 1, "tag": tag(51)}, {"epoch": 1, "tag": tag(52)}]
    red = {"class": "red", "ci": "failure", "fp": tag(80)}
    assert report(desk, device, watch, pulls=[pull(1, **red, links=links)]).json() == {"changed": True}
    assert report(desk, device, watch, pulls=[pull(1, **red, links=links[::-1])]).json() == {"changed": False}
    assert desk.fleet.rows("SELECT count(*) FROM hub.repo_change") == [(5,)]


def test_a_failed_read_is_kept_on_the_entry(desk: Desk) -> None:
    watch, device = added(desk), reader(desk)
    assert report(desk, device, watch, error="github_not_connected").json() == {"changed": True}
    assert report(desk, device, watch, error="github_not_connected").json() == {"changed": False}
    listed = desk.scene.reader.browser.get(watches_path(desk)).json()["watches"][0]
    assert (listed["read_error"], listed["read_at"]) == ("github_not_connected", "2026-12-12T12:00:00.000Z")
    assert report(desk, device, watch, snapshot=SNAPSHOT).json() == {"changed": True}
    assert desk.scene.reader.browser.get(watches_path(desk)).json()["watches"][0]["read_error"] is None


def test_a_report_of_another_device_or_form_is_refused(desk: Desk) -> None:
    watch = added(desk)
    stranger, _ = desk.fleet.platform_device()
    assert report(desk, stranger, watch, snapshot=SNAPSHOT).status_code == 404
    device = reader(desk)
    assert report(desk, desk.scene.device, watch, snapshot=SNAPSHOT).status_code == 403
    assert report(desk, device, new_id(), snapshot=SNAPSHOT).status_code == 404
    assert report(desk, device, watch, pulls=[pull(1), pull(1)]).status_code == 400
    # a body or a link tag under an epoch the workgroup does not have opens for nobody
    for changes, pointer in (
        ({"epoch": 9}, "/pulls/0/epoch"),
        ({"links": [{"epoch": 9, "tag": tag(51)}]}, "/pulls/0/links"),
    ):
        refused = report(desk, device, watch, pulls=[pull(1, **changes)])
        assert refused.status_code == 400
        assert refused.json()["detail"]["pointers"] == [pointer]
    bad = desk.client(device).post(
        f"/v1/device/repo-overview/{watch}", json={"read_at": "yesterday"}, extensions=NOT_CONTRACT
    )
    assert bad.status_code == 400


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
    watch, device = added(desk), reader(desk)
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
    assert report(desk, device, watch, snapshot=red, pulls=pulls).status_code == 200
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
    shown, device = added(desk), reader(desk)
    hidden = hidden_workgroup(desk)
    secret = add(desk, wg_id=hidden)
    assert secret.status_code == 200, secret.text
    watch = str(secret.json()["id"])
    report(desk, device, watch, snapshot=SNAPSHOT, pulls=[pull(1)])
    report(desk, device, shown, snapshot=SNAPSHOT, pulls=[pull(2)])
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
    watch, device = added(desk), reader(desk)
    # the clock writes microseconds, the answer names milliseconds: a page goes on in the answer's time
    desk.hub.clock.advance(0.0003)
    report(desk, device, watch, snapshot=SNAPSHOT, pulls=[pull(1), pull(2), pull(3)])
    report(desk, device, watch, snapshot={**SNAPSHOT, "branches": {**SNAPSHOT["branches"], "main": "failure"}})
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


# -- the ignore list ---------------------------------------------------------------------------------------------------


def ignores_path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/repo-ignores"


def ignore(desk: Desk, watch: str, index: int, actor: Actor | None = None) -> Any:
    return (actor or desk.scene.reader).browser.post(ignores_path(desk), json={"watch_id": watch, "tag": tag(index)})


def test_a_member_ignores_pull_requests_of_their_own_overview(desk: Desk, published: publish.MemoryPublisher) -> None:
    """The person's ignored pull requests leave their list and their counts (per repository and in total); the counts
    and lists of every other person stay the hub's; `ignored=1` lists only the ignored ones, release or not."""
    watch, device = added(desk), reader(desk)
    pulls = [
        pull(1),
        pull(2, **{"class": "conflict", "mergeable": "conflict"}),
        pull(3, **{"class": "draft", "draft": True}),
        pull(4, **{"class": "release", "release": True, "counted": False}),
        pull(5, **{"class": "waiting", "counted": False}),
        pull(6, **{"class": "waiting", "ci": "pending"}),
    ]
    assert report(desk, device, watch, snapshot=SNAPSHOT, pulls=pulls).status_code == 200
    published.clear()
    first = ignore(desk, watch, 2)
    assert first.status_code == 200, first.text
    ignored = first.json()
    assert ignored["added"] is True
    # ignoring it again answers the same row and writes nothing
    assert ignore(desk, watch, 2).json() == {"id": ignored["id"], "added": False}
    # a release one, an uncounted one, a counted one of no counted class and one the hub does not hold open
    for index in (4, 5, 6, 9):
        assert ignore(desk, watch, index).json()["added"] is True
    audited = [(row["target_id"], row["actor_id"]) for row in audit_rows(desk, "repo_ignore.add")]
    assert (len(audited), audited[0]) == (5, (ignored["id"], desk.scene.reader.id))
    # only the person's own browsers read again
    assert {(item.audience.kind, str(item.audience.id)) for item in frames(published, "repo_overview")} == {
        ("user", desk.scene.reader.id)
    }
    mine = overview(desk).json()
    (repo,) = mine["repos"]
    counts = {"open": 2, "draft": 1, "conflict": 0, "red": 0, "ready": 1, "superseded": 0, "open_issues": 3}
    assert (repo["counts"], mine["totals"], repo["ignored"]) == (counts, counts, 4)
    listed = overview(desk, watch=watch, pulls="1").json()["repos"][0]["pulls"]
    assert {(item["tag"], item["ignored"]) for item in listed} == {(tag(1), False), (tag(3), False)}
    assert overview(desk, watch=watch, pulls="1", release="1").json()["repos"][0]["pulls"] == []
    only = overview(desk, watch=watch, pulls="1", ignored="1").json()["repos"][0]["pulls"]
    assert {(item["tag"], item["ignored"]) for item in only} == {(tag(index), True) for index in (2, 4, 5, 6)}
    # another member's overview is untouched
    theirs = overview(desk, actor=desk.scene.writer).json()["repos"][0]
    assert (theirs["counts"]["open"], theirs["counts"]["conflict"], theirs["ignored"]) == (4, 1, 0)
    # the list names the person's rows (oldest first: the test clock stands, so compared as a set); another member
    # sees none of them
    rows = desk.scene.reader.browser.get(ignores_path(desk)).json()
    assert rows["max"] == store.IGNORE_MAX
    assert {(item["watch_id"], item["tag"]) for item in rows["ignores"]} == {
        (watch, tag(index)) for index in (2, 4, 5, 6, 9)
    }
    assert desk.scene.writer.browser.get(ignores_path(desk)).json()["ignores"] == []
    # nobody else ends a person's row; the person ends it, the row stays (E-66) and the pull request counts again
    assert desk.scene.writer.browser.post(f"{ignores_path(desk)}/{ignored['id']}/remove", json={}).status_code == 404
    published.clear()
    removed = desk.scene.reader.browser.post(f"{ignores_path(desk)}/{ignored['id']}/remove", json={})
    assert removed.json() == {"id": ignored["id"], "removed": True}
    assert audit_rows(desk, "repo_ignore.remove")[0]["target_id"] == ignored["id"]
    assert [item.audience.kind for item in frames(published, "repo_overview")] == ["user"]
    assert desk.scene.reader.browser.post(f"{ignores_path(desk)}/{ignored['id']}/remove", json={}).status_code == 404
    assert desk.fleet.rows("SELECT removed_by FROM hub.repo_ignore WHERE id = %s", ignored["id"]) == [
        (UUID(desk.scene.reader.id),)
    ]
    assert overview(desk).json()["repos"][0]["counts"]["conflict"] == 1
    # ignoring it again is a new row
    assert ignore(desk, watch, 2).json()["id"] != ignored["id"]


def test_the_changes_leave_the_ignored_pull_requests_out(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The changes after a time leave the pull requests a person ignores out for that person only, in the query, so
    the pages and `more` count only what the person gets; branch changes have no pull request and stay."""
    watch, device = added(desk), reader(desk)
    pulls = [pull(1), pull(2, **{"class": "conflict", "mergeable": "conflict"}), pull(3), pull(6)]
    assert report(desk, device, watch, snapshot=SNAPSHOT, pulls=pulls).status_code == 200
    for index in (2, 6):
        assert ignore(desk, watch, index).json()["added"] is True
    red = {**SNAPSHOT, "branches": {**SNAPSHOT["branches"], "develop": "failure"}}
    assert report(desk, device, watch, snapshot=red, pulls=[pull(2, **{"class": "red", "ci": "failure"})]).json() == {
        "changed": True
    }
    since = "2026-01-01T00:00:00.000Z"
    seen = overview(desk, since=since).json()
    assert {(item.get("tag"), item["kind"]) for item in seen["changes"]} == {
        (tag(1), "opened"),
        (tag(3), "opened"),
        (None, "branch"),
    }
    theirs_changes = overview(desk, actor=desk.scene.writer, since=since).json()["changes"]
    assert {(tag(2), "opened"), (tag(2), "class"), (tag(6), "opened")} <= {
        (item.get("tag"), item["kind"]) for item in theirs_changes
    }
    # the pages count only what the owner gets: two, then the last one
    monkeypatch.setattr(store, "CHANGES_MAX", 2)
    page = overview(desk, since=since).json()
    assert (len(page["changes"]), page["more"]) == (2, True)
    last = page["changes"][-1]
    rest = overview(desk, since=last["at"], after=last["id"]).json()
    assert (len(rest["changes"]), rest["more"]) == (1, False)
    assert {item["id"] for item in page["changes"] + rest["changes"]} == {item["id"] for item in seen["changes"]}


def test_the_ignore_list_refuses_what_the_caller_does_not_read(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    watch = added(desk)
    hidden = add(desk, wg_id=hidden_workgroup(desk))
    secret = str(hidden.json()["id"])
    # an entry of a workgroup the caller does not read, an unknown one and a removed one are not found
    assert ignore(desk, secret, 1).status_code == 404
    assert ignore(desk, new_id(), 1).status_code == 404
    assert ignore(desk, secret, 1, actor=desk.scene.admin).json()["added"] is True
    gone = added(desk)
    desk.scene.admin.browser.post(f"{watches_path(desk)}/{gone}/remove", json={})
    assert ignore(desk, gone, 1).status_code == 404
    # a stranger reads and writes nothing (a write on a known organization is forbidden), a malformed tag is refused
    assert desk.scene.stranger.browser.get(ignores_path(desk)).status_code == 404
    assert ignore(desk, watch, 1, actor=desk.scene.stranger).status_code == 403
    bad = desk.scene.reader.browser.post(
        ignores_path(desk), json={"watch_id": watch, "tag": "short"}, extensions=NOT_CONTRACT
    )
    assert bad.status_code == 400
    assert desk.scene.reader.browser.post(f"{ignores_path(desk)}/nope/remove", json={}).status_code == 404
    assert overview(desk, contract=False, params={"ignored": "2"}).json()["detail"]["pointers"] == ["/ignored"]
    # the rows of an entry that was removed, or that the caller no longer reads, are not listed
    kept = ignore(desk, watch, 3)
    assert kept.status_code == 200
    desk.scene.admin.browser.post(f"{watches_path(desk)}/{watch}/remove", json={})
    assert desk.scene.reader.browser.get(ignores_path(desk)).json()["ignores"] == []
    admin = desk.scene.admin.browser.get(ignores_path(desk)).json()["ignores"]
    assert [item["watch_id"] for item in admin] == [secret]
    monkeypatch.setattr(store, "IGNORE_MAX", 1)
    assert ignore(desk, secret, 2, actor=desk.scene.admin).json()["error"] == "quota_exceeded"
    # the reader's row of the removed entry, which the reader neither sees nor ends, takes no place of the quota
    fresh = added(desk)
    assert desk.fleet.rows(
        "SELECT count(*) FROM hub.repo_ignore WHERE user_id = %s AND removed_at IS NULL", desk.scene.reader.id
    ) == [(1,)]
    assert ignore(desk, fresh, 1).json()["added"] is True
    # nor does the admin's row once its entry is removed
    desk.scene.admin.browser.post(f"{watches_path(desk)}/{secret}/remove", json={})
    assert ignore(desk, fresh, 2, actor=desk.scene.admin).json()["added"] is True


def test_store_helpers_without_entries(desk: Desk) -> None:
    with desk.hub.pool.connection() as connection:
        assert store._ignored_open(connection, UUID(desk.scene.reader.id), []) == {}
        assert store._counts(connection, []) == {}
        assert store._snapshots(connection, []) == {}
        assert store._open_pulls(connection, []) == {}
        assert store._tasks(connection, UUID(desk.scene.wg), []) == {}
        org = UUID(desk.scene.org)
        assert store.changes(connection, org, UUID(desk.scene.reader.id), desk.hub.clock()) == {
            "changes": [],
            "more": False,
        }
