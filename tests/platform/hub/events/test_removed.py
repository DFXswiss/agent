"""U-HUB-events (removed events): `GET /v1/scopes/{scope_id}/removed-events` - the placeholders of a task's events the
cleanup class `event-contents-2026-12` removed (the owner's decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event
contents), with the rights of the events read, and the kept signed events byte for byte as before (03-api.md section
4.4)."""

from __future__ import annotations

from typing import Any

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.storage import contents
from agent_hub.storage.counts import Pruned
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id

SIZE = contents.CAP_BYTES + 808


def stored_before_the_cutoff(scene: Scene, session: str, kind: str) -> int:
    """An event an older runner stored before 2026-12-14 with a sealed content above the cap (the hub clock of the
    tests is 2026-11-21): the next seq of the session's scope, its header facts those of the session's newest event,
    its content `SIZE` bytes. Its bytes are never read: it is removed before anything verifies it."""
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute(
            "WITH newest AS (SELECT * FROM hub.event WHERE session_id = %(session)s ORDER BY scope_seq DESC LIMIT 1),"
            " head AS (UPDATE hub.scope_head h SET seq = h.seq + 1 FROM newest n WHERE h.scope_id = n.scope_id"
            " RETURNING h.seq)"
            " INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id,"
            " author_kind, kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT n.scope_id, head.seq, %(id)s, n.scope, n.org_id, n.wg_id, n.task_id, n.session_id, n.author_id,"
            " n.author_kind, %(kind)s, n.ref, n.epoch, n.ts, n.lh, n.header_text, %(ct)s, n.sig, %(size)s,"
            " n.received_at FROM newest n, head RETURNING scope_seq",
            {"session": session, "id": new_id(), "kind": kind, "ct": bytes(SIZE), "size": SIZE},
        ).fetchone()
    assert row is not None
    return int(row[0])


def removed(scene: Scene, **query: str) -> Any:
    return scene.reader.browser.get(f"/v1/scopes/{scene.wg}/removed-events", params=query)


def test_the_placeholder_stands_where_the_event_was_and_the_rest_is_unchanged(scene: Scene) -> None:
    task, session = scene.start_session()
    scene.append(scene.device, scene.session_event(scene.device, session))
    gone = stored_before_the_cutoff(scene, session, "workvm.run")
    scene.append(scene.device, scene.session_event(scene.device, session))
    before = scene.read(scene.reader, task=task).json()
    assert [item["scope_seq"] for item in before["events"]] == [1, gone, 3]
    assert removed(scene, task=task).json() == {"removed": [], "next_before": None}

    hub = scene.world.hub
    assert contents.prune_all(hub.pool, hub.clock()) == Pruned(1, SIZE)

    after = scene.read(scene.reader, task=task).json()
    # the kept events are the signed originals, byte for byte; the head stays
    assert after["events"] == [item for item in before["events"] if item["scope_seq"] != gone]
    assert after["head"] == before["head"] == 3
    author = before["events"][0]["event"]["header"]["author"]
    response = removed(scene, task=task)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "removed": [
            {
                "scope_seq": gone,
                "kind": "workvm.run",
                "ts": before["events"][0]["event"]["header"]["ts"],
                "task": task,
                "session": session,
                "author": author,
                "received_at": format_time(hub.clock()),
                "removed_at": format_time(hub.clock()),
                "reason": "cleanup-2026-12",
            }
        ],
        "next_before": None,
    }
    # another task has none
    other, _ = scene.start_session()
    assert removed(scene, task=other).json() == {"removed": [], "next_before": None}


def test_pages_newest_first(scene: Scene) -> None:
    task, session = scene.start_session()
    scene.append(scene.device, scene.session_event(scene.device, session))
    seqs = [stored_before_the_cutoff(scene, session, kind) for kind in ("operation.result", "workvm.run", "workvm.run")]
    hub = scene.world.hub
    assert contents.prune_all(hub.pool, hub.clock()) == Pruned(3, 3 * SIZE)
    first = removed(scene, task=task, limit="2").json()
    assert ([item["scope_seq"] for item in first["removed"]], first["next_before"]) == ([seqs[2], seqs[1]], seqs[1])
    rest = removed(scene, task=task, limit="2", before=str(first["next_before"])).json()
    assert ([item["scope_seq"] for item in rest["removed"]], rest["next_before"]) == ([seqs[0]], None)


def test_a_page_without_a_limit_holds_a_thousand_and_names_the_next(
    scene: Scene, owner: psycopg.Connection[Any]
) -> None:
    """More placeholders than one page: without `limit` the answer holds the newest 1,000 and names where the next
    page begins. Those of another task and of another scope are not listed."""
    (task, session), (other, _session) = scene.start_session(), scene.start_session()
    for scope, of, first, last in (
        (scene.wg, task, 1, 1_002),
        (scene.wg, other, 1_003, 1_004),
        (scene.draft.default_wg, task, 1, 2),
    ):
        owner.execute(
            "INSERT INTO hub.event_removed (scope_id, scope_seq, id, org_id, wg_id, task_id, session_id, author_id,"
            " kind, ts, size, received_at, reason, removed_at) SELECT %(scope)s, n,"
            " overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, %(org)s, %(scope)s, %(task)s,"
            " %(session)s, %(author)s, 'workvm.run', %(now)s, 9000, %(now)s, 'cleanup-2026-12', %(now)s"
            " FROM generate_series(%(first)s::int, %(last)s::int) n",
            {
                "scope": scope,
                "org": scene.org,
                "task": of,
                "session": session,
                "author": scene.device.id,
                "now": scene.world.hub.clock(),
                "first": first,
                "last": last,
            },
        )
    newest = removed(scene, task=task).json()
    assert [item["scope_seq"] for item in newest["removed"]] == list(range(1_002, 2, -1))
    assert newest["next_before"] == 3
    rest = removed(scene, task=task, before="3").json()
    assert ([item["scope_seq"] for item in rest["removed"]], rest["next_before"]) == ([2, 1], None)


def test_rights_and_parameters(scene: Scene) -> None:
    task, _session = scene.start_session()
    assert scene.stranger.browser.get(f"/v1/scopes/{scene.wg}/removed-events", params={"task": task}).json() == {
        "error": "not_found"
    }
    assert scene.reader.browser.get(f"/v1/scopes/{new_id()}/removed-events", params={"task": task}).status_code == 404
    for query in (
        {},
        {"task": "x"},
        {"task": task, "before": "-1"},
        {"task": task, "limit": "0"},
        {"task": task, "limit": "1001"},
    ):
        response = scene.reader.browser.get(
            f"/v1/scopes/{scene.wg}/removed-events", params=query, extensions={"contract": False}
        )
        assert response.json() == {"error": "request_invalid"}, query


def test_an_org_scope_and_a_malformed_scope(scene: Scene) -> None:
    """The org scope is read with the org member's right (no event of a task lies there, so its answer is empty); a
    scope ID that is no canonical UUID is `404 not_found` like an unknown one."""
    task, _session = scene.start_session()
    org = scene.reader.browser.get(f"/v1/scopes/{scene.org}/removed-events", params={"task": task})
    assert (org.status_code, org.json()) == (200, {"removed": [], "next_before": None})
    stranger = scene.stranger.browser.get(f"/v1/scopes/{scene.org}/removed-events", params={"task": task})
    assert stranger.json() == {"error": "not_found"}
    for scope in ("not-a-uuid", scene.wg.upper()):
        response = scene.reader.browser.get(
            f"/v1/scopes/{scope}/removed-events", params={"task": task}, extensions={"contract": False}
        )
        assert (response.status_code, response.json()) == (404, {"error": "not_found"}), scope
