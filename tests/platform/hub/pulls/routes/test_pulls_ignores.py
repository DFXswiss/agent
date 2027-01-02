"""U-HUB-pulls-ignores (ADR-1035 amendment 1 as ADR-1137 re-keys it, "Coordination with open pull requests"): a member
ignores core pull requests for themselves - named by repository (or alias) and number, kept as a row of
`hub.core_pull_ignore` on the pull request's row - and the reads of the core pull requests leave them out of that
member's answer (`ignored=0`, the default) or list only them (`ignored=1`), never anybody else's; each change audited,
the quota held, a stranger refused, a malformed request refused."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.pulls import counts, ignores, read, routes
from agent_hub.stream.bus import STREAM_CHANNEL, decode
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed

Json = dict[str, Any]


def base(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls"


def get(desk: Desk, path: str = "", status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status == 400 else {}
    response = (actor or desk.scene.reader).browser.get(base(desk) + path, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def ignore(desk: Desk, repo: Any, number: Any, status: int = 200, actor: Any = None) -> Json:
    extensions = NOT_CONTRACT if status == 400 else {}
    response = (actor or desk.scene.reader).browser.post(
        f"{base(desk)}/ignores", json={"repo": repo, "number": number}, extensions=extensions
    )
    assert response.status_code == status, response.text
    return dict(response.json())


def unignore(desk: Desk, row: str, status: int = 200, actor: Any = None) -> Json:
    response = (actor or desk.scene.reader).browser.post(f"{base(desk)}/ignores/{row}/remove", json={})
    assert response.status_code == status, response.text
    return dict(response.json())


def audit(desk: Desk, action: str) -> list[tuple[str, str]]:
    rows = desk.fleet.rows("SELECT actor_id, target_id FROM hub.audit WHERE action = %s ORDER BY seq", action)
    return [(str(row[0]), str(row[1])) for row in rows]


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def estate(seed: Seed) -> dict[str, str]:
    """A listed repository with an alias and pull requests of several classes, a release and a merged one, a second
    listed repository, an unlisted one and one of another organization."""
    agent = seed.repo("dfxswiss/agent", alias="agent")
    api = seed.repo("dfxswiss/api")
    gone = seed.repo("dfxswiss/gone", unlisted_at=seed.now)
    other = seed.repo("dfxswiss/elsewhere", org=seed.id())
    ids = {
        "agent": agent,
        "api": api,
        "one": seed.pull(agent, 1),
        "draft": seed.pull(agent, 2, draft=True, **{"class": "draft"}),
        "ready": seed.pull(agent, 3, merge_ready=True, **{"class": "merge_ready"}),
        "release": seed.pull(
            agent, 4, head="develop", base="staging", counted=False, release=True, **{"class": "release"}
        ),
        "merged": seed.pull(agent, 5, state="merged", merged_by="someone", merged_at=seed.now, closed_at=seed.now),
        "api_one": seed.pull(api, 1),
        "gone_one": seed.pull(gone, 1),
        "other_one": seed.pull(other, 1),
    }
    seed.judge()  # the hub's merge decision holds none of them
    return ids


def change(seed: Seed, repo: str, number: int, seconds: int) -> str:
    found = seed.id()
    seed.insert(
        "core_pull_change",
        {
            "id": found,
            "org_id": seed.org,
            "repo_id": repo,
            "number": number,
            "at": seed.now + timedelta(seconds=seconds),
            "kind": "ci",
            "to_value": "success",
            "cause": "reconcile",
        },
    )
    return found


def test_a_member_ignores_and_lists_and_ends_their_own_rows(desk: Desk, seed: Seed) -> None:
    ids = estate(seed)
    first = ignore(desk, "DFXswiss/Agent", 2)
    assert (first["pull_id"], first["added"]) == (ids["draft"], True)
    # the same pull request again, by its alias: the active row, no second row and no second audit row
    assert ignore(desk, "agent", 2) == {**first, "added": False}
    merged = ignore(desk, "dfxswiss/agent", 5)
    listed = get(desk, "/ignores")
    assert listed["max"] == ignores.IGNORE_MAX
    # oldest first by time, then ID: the test's clock stands still, so both rows have one time and the order of their
    # IDs is the hub's answer
    assert [item["id"] for item in listed["ignores"]] == sorted([first["id"], merged["id"]])
    assert sorted(listed["ignores"], key=lambda item: item["number"]) == [
        {
            "id": first["id"],
            "pull_id": ids["draft"],
            "repo": "dfxswiss/agent",
            "alias": "agent",
            "number": 2,
            "title": "Pull 2",
            "state": "open",
            "created_at": "2026-11-21T12:00:00.123Z",
        },
        {
            "id": merged["id"],
            "pull_id": ids["merged"],
            "repo": "dfxswiss/agent",
            "alias": "agent",
            "number": 5,
            "title": "Pull 5",
            "state": "merged",
            "created_at": "2026-11-21T12:00:00.123Z",
        },
    ]
    reader = str(desk.scene.reader.id)
    assert audit(desk, "pull_ignore.add") == [(reader, first["id"]), (reader, merged["id"])]
    # another member's list is their own; they cannot end the reader's row
    assert get(desk, "/ignores", actor=desk.scene.writer)["ignores"] == []
    unignore(desk, first["id"], status=404, actor=desk.scene.writer)
    assert unignore(desk, first["id"]) == {"id": first["id"], "pull_id": ids["draft"], "removed": True}
    assert audit(desk, "pull_ignore.remove") == [(reader, first["id"])]
    unignore(desk, first["id"], status=404)
    unignore(desk, "not-an-id", status=404)
    assert [item["number"] for item in get(desk, "/ignores")["ignores"]] == [5]
    # ignoring it again is a new row; the ended one stays (E-66)
    again = ignore(desk, "dfxswiss/agent", 2)
    assert again["added"] is True
    assert again["id"] != first["id"]
    rows = desk.fleet.rows("SELECT count(*) FILTER (WHERE removed_at IS NOT NULL) FROM hub.core_pull_ignore")
    assert rows[0][0] == 1


def test_a_row_of_an_unlisted_repository_is_kept_but_not_listed(desk: Desk, seed: Seed) -> None:
    ids = estate(seed)
    row = ignore(desk, "dfxswiss/api", 1)
    seed.run("UPDATE hub.core_repo SET unlisted_at = %(now)s WHERE id = %(id)s", {"now": seed.now, "id": ids["api"]})
    assert get(desk, "/ignores")["ignores"] == []
    assert desk.fleet.rows("SELECT removed_at FROM hub.core_pull_ignore WHERE id = %s", row["id"]) == [(None,)]


@pytest.mark.parametrize(
    ("repo", "number"),
    [("dfxswiss/agent", 77), ("dfxswiss/gone", 1), ("dfxswiss/elsewhere", 1), ("nope", 1), ("dfxswiss/api", 2)],
)
def test_only_a_pull_request_of_a_listed_repository_of_the_org_is_ignored(
    desk: Desk, seed: Seed, repo: str, number: int
) -> None:
    estate(seed)
    assert ignore(desk, repo, number, status=404)["error"] == "not_found"
    assert desk.fleet.rows("SELECT count(*) FROM hub.core_pull_ignore") == [(0,)]


@pytest.mark.parametrize(
    "body",
    [
        {"repo": "dfxswiss/agent", "number": 0},
        {"repo": "dfxswiss/agent", "number": 2**31},
        {"repo": "dfxswiss/agent", "number": "1"},
        {"repo": "Agent", "number": 1},
        {"repo": "no repo", "number": 1},
        {"repo": "dfxswiss/agent"},
        {"repo": "dfxswiss/agent", "number": 1, "extra": True},
    ],
)
def test_a_malformed_body_is_refused(desk: Desk, seed: Seed, body: Json) -> None:
    estate(seed)
    response = desk.scene.reader.browser.post(f"{base(desk)}/ignores", json=body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text


def test_the_quota_counts_every_active_row_of_the_member(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails when the quota counts only the rows of listed repositories (`ignores.ACTIVE`): the rows of an unlisted
    repository came back when it was listed again on the same row, and the list answered more than its bound."""
    ids = estate(seed)
    monkeypatch.setattr(ignores, "IGNORE_MAX", 2)
    ignore(desk, "dfxswiss/api", 1)
    first = ignore(desk, "dfxswiss/agent", 1)
    assert ignore(desk, "dfxswiss/agent", 2, status=413)["error"] == "quota_exceeded"
    # the same one again answers its row
    assert ignore(desk, "dfxswiss/api", 1)["added"] is False
    # a row of a repository no longer listed still counts, and shows again once the repository is listed again
    for unlisted in (seed.now, None):
        seed.run("UPDATE hub.core_repo SET unlisted_at = %(at)s WHERE id = %(id)s", {"at": unlisted, "id": ids["api"]})
        assert ignore(desk, "dfxswiss/agent", 2, status=413)["error"] == "quota_exceeded"
    assert len(get(desk, "/ignores")["ignores"]) == 2
    # an ended row no longer counts
    unignore(desk, first["id"])
    assert ignore(desk, "dfxswiss/agent", 2)["added"] is True


def test_the_list_answers_at_most_its_bound(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fails when the list has no limit (`ignores.LISTED`): rows written before a lower bound stay active."""
    ids = estate(seed)
    rows = [seed.id() for _ in range(3)]
    for row, pull in zip(rows, ("one", "draft", "ready"), strict=True):
        seed.insert(
            "core_pull_ignore",
            {
                "id": row,
                "org_id": seed.org,
                "user_id": desk.scene.reader.id,
                "core_pull_id": ids[pull],
                "created_at": seed.now,
            },
        )
    monkeypatch.setattr(ignores, "IGNORE_MAX", 2)
    listed = get(desk, "/ignores")
    assert ([item["id"] for item in listed["ignores"]], listed["max"]) == (rows[:2], 2)


def test_a_stranger_ignores_nothing(desk: Desk, seed: Seed) -> None:
    estate(seed)
    stranger = desk.scene.stranger
    assert ignore(desk, "dfxswiss/agent", 1, status=403, actor=stranger)["error"] == "forbidden"
    get(desk, "/ignores", status=404, actor=stranger)
    row = ignore(desk, "dfxswiss/agent", 1)
    unignore(desk, row["id"], status=403, actor=stranger)


def test_every_change_of_the_list_reaches_the_other_pages_of_the_person(
    desk: Desk, seed: Seed, migrated_db: HubDatabase
) -> None:
    """KONZEPT E-105, also for a merged pull request, which no count holds: the frame `pulls` leaves with the commit, to
    the person alone. Red before: only changed counts sent one, so another tab kept the merged list of before."""
    estate(seed)
    reader = ("user", str(desk.scene.reader.id), {"org_id": str(desk.scene.org)})
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as listener:
        listener.execute(f"LISTEN {STREAM_CHANNEL}")

        def told() -> list[tuple[str, str, Json]]:
            """Who got a frame `pulls` since the last look, with its data."""
            items = [decode(one.payload).item for one in listener.notifies(timeout=0.2) if one.payload]
            return [(one.audience.kind, str(one.audience.id), dict(one.data)) for one in items if one.frame == "pulls"]

        row = ignore(desk, "dfxswiss/agent", 5)
        assert told() == [reader]
        assert seed.count() == 0  # no count changed, so the job tells nobody
        assert ignore(desk, "dfxswiss/agent", 5)["added"] is False
        ignore(desk, "dfxswiss/agent", 77, status=404)
        assert told() == []  # nothing changed
        unignore(desk, row["id"])
        assert told() == [reader]
        unignore(desk, row["id"], status=404)
        assert told() == []


def test_the_reads_leave_out_what_the_caller_ignores(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each change wakes the job that counts for the person (`agent_hub.pulls.counts`, KONZEPT E-105)."""
    woken: list[str] = []
    monkeypatch.setattr(routes, "wake", woken.append)
    ids = estate(seed)
    before = get(desk, "/summary")
    assert (before["repos"][0]["ignored"], before["ignored"]) == (0, 0)
    rows = [ignore(desk, "dfxswiss/agent", number) for number in (2, 3, 4, 5)]
    assert woken == [counts.JOB.name] * 4
    assert ignore(desk, "dfxswiss/agent", 2)["added"] is False
    assert len(woken) == 4  # the active row: nothing changed
    assert get(desk, "/summary")["totals"] == before["totals"]  # no request counts
    assert seed.count() == 2  # the person's row of the repository and the one of all of them
    summary = get(desk, "/summary")
    agent = summary["repos"][0]
    # the draft and the merge-ready one leave the counts, the release one the release count; the merged one is no open
    assert (agent["counts"]["open"], agent["counts"]["draft"], agent["counts"]["merge_ready"]) == (1, 0, 0)
    assert agent["counts"]["release"] == 0
    assert (agent["ignored"], summary["repos"][1]["ignored"], summary["ignored"]) == (3, 0, 3)
    assert summary["totals"]["open"] == before["totals"]["open"] - 2
    # another member's reads are untouched
    assert get(desk, "/summary", actor=desk.scene.writer)["repos"][0]["counts"] == before["repos"][0]["counts"]

    def listed(**params: str) -> list[tuple[str, int, bool]]:
        response = desk.scene.reader.browser.get(base(desk), params=params)
        assert response.status_code == 200, response.text
        return [(item["repo"], item["number"], item["ignored"]) for item in response.json()["pulls"]]

    assert listed() == [("dfxswiss/api", 1, False), ("dfxswiss/agent", 1, False)]
    assert listed(ignored="0", repo="agent") == [("dfxswiss/agent", 1, False)]
    # only the ignored ones, release or not; `release` and `class` still filter them
    assert listed(ignored="1") == [("dfxswiss/agent", n, True) for n in (4, 3, 2)]
    assert listed(ignored="1", release="0") == [("dfxswiss/agent", n, True) for n in (3, 2)]
    assert listed(ignored="1", release="1") == [("dfxswiss/agent", 4, True)]
    assert listed(ignored="1", **{"class": "draft"}) == [("dfxswiss/agent", 2, True)]
    assert listed(ignored="1", state="merged") == [("dfxswiss/agent", 5, True)]
    assert listed(release="1") == []
    assert listed(state="merged") == []
    assert len(get(desk, "", actor=desk.scene.writer)["pulls"]) == 4
    # one pull request answers also when it is ignored, and says so
    assert get(desk, "/dfxswiss/agent/2")["ignored"] is True
    assert get(desk, "/dfxswiss/agent/1")["ignored"] is False
    assert get(desk, "/dfxswiss/agent/2", actor=desk.scene.writer)["ignored"] is False
    assert ids["one"] in {item["id"] for item in get(desk)["pulls"]}
    # the last one no longer ignored: the person's rows stay and say what everybody's do
    for row in rows:
        unignore(desk, row["id"])
    assert len(woken) == 8
    assert seed.count() == 2
    assert get(desk, "/summary") == before


def test_the_change_feed_leaves_out_what_the_caller_ignores(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = estate(seed)
    kept = [change(seed, ids["agent"], 1, 1), change(seed, ids["api"], 1, 3)]
    hidden = [change(seed, ids["agent"], 2, 2), change(seed, ids["agent"], 2, 4)]
    ignore(desk, "dfxswiss/agent", 2)
    assert [item["id"] for item in get(desk, "/changes")["changes"]] == kept
    assert [item["id"] for item in get(desk, "/changes", ignored="1")["changes"]] == hidden
    everything = [kept[0], hidden[0], kept[1], hidden[1]]
    assert [item["id"] for item in get(desk, "/changes", actor=desk.scene.writer)["changes"]] == everything
    # a page counts only what the caller gets
    monkeypatch.setattr(read, "CHANGES_MAX", 1)
    page = get(desk, "/changes")
    assert ([item["id"] for item in page["changes"]], page["more"], page["next"]) == ([kept[0]], True, kept[0])
    last = get(desk, "/changes", after=page["next"])
    assert ([item["id"] for item in last["changes"]], last["more"]) == ([kept[1]], False)
    # the feed of only the ignored ones pages in the same order (time, then ID), after a change or a time
    page = get(desk, "/changes", ignored="1")
    assert ([item["id"] for item in page["changes"]], page["more"], page["next"]) == ([hidden[0]], True, hidden[0])
    last = get(desk, "/changes", ignored="1", after=page["next"])
    assert ([item["id"] for item in last["changes"]], last["more"]) == ([hidden[1]], False)
    since = get(desk, "/changes", ignored="1", since="2026-11-21T12:00:03.000Z")
    assert [item["id"] for item in since["changes"]] == [hidden[1]]


@pytest.mark.parametrize(("path", "params"), [("", {"ignored": "2"}), ("/changes", {"ignored": "yes"})])
def test_a_malformed_ignored_is_refused(desk: Desk, path: str, params: dict[str, str]) -> None:
    response = desk.scene.reader.browser.get(base(desk) + path, params=params, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == {"pointers": ["/ignored"]}
