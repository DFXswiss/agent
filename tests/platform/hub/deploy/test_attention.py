"""U-HUB-deploy (attention): the attention records of open deploy requests and their notification `deploy.attention`
(ADR-849 section 7, an amendment of ADR-076).

Covered: a proposal opens one record per person to ask who reads the workgroup, each `needs_decision/approval` with the
reference `deploy:<target>:<request ID>` and the link to the approval page, listed for that person and counted in
"Waiting for me"; the record ends on a newer proposal, on expiry (the job `deploy.attention`), on a deployed status, on
the target's retirement, on a change of the people to ask and when the person no longer reads the workgroup; and every
person is told exactly once per request - not again on a repeated entry, a run of the job, an unrelated status or the
return of a person who read the workgroup again.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import attention, jobs, mailbox
from agent_hub.device.tasks import encode_cursor
from agent_hub.jobs import Job
from agent_hub.notifications import view
from agent_hub.push import sender
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.deploy.support import Bench, Device
from tests.platform.hub.orgs.support import Actor


def _records(bench: Bench, target: str) -> list[tuple[str, str]]:
    """`(person, request)` of the target's records, by person."""
    rows = bench.rows(
        "SELECT user_id::text, request FROM hub.deploy_attention WHERE target_id = %s ORDER BY user_id", target
    )
    return [(row[0], row[1]) for row in rows]


def _told(bench: Bench) -> list[tuple[str, str]]:
    """`(recipient, ref)` of every `deploy.attention` row, in the order written."""
    rows = bench.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = 'deploy.attention'"
        " ORDER BY created_at, recipient_id"
    )
    return [(row[0], row[1]) for row in rows]


def _propose(bench: Bench, target: str, device: Device, hours: float = 24) -> str:
    proposal, text = bench.proposal(target, device, hours=hours)
    response = bench.post_entry("proposal", device, target, proposal)
    assert response.status_code == 201, response.text
    return mailbox.request_id(text)


def _sweep(bench: Bench) -> int:
    return jobs.sweep(bench.hub.app.state.hub)


def _listed(bench: Bench, person: Actor) -> list[dict[str, Any]]:
    response = person.browser.get(f"/v1/orgs/{bench.desk.scene.org}/deploy-attention")
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def _mine(bench: Bench, person: Actor) -> tuple[int, int]:
    response = person.browser.get(f"/v1/orgs/{bench.desk.scene.org}/attention/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    # no task waits in these scenes: the deploy requests are never part of the tasks alone (LISTS-WAITING-TASKS)
    assert body["needs_decision_mine_tasks"] == 0
    return body["needs_decision"], body["needs_decision_mine"]


def _access(bench: Bench, person: Actor, revoked: int | None) -> None:
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.wg_access SET revoked_seq = %s WHERE wg_id = %s AND user_id = %s",
            (revoked, bench.wg, person.id),
        )


def test_the_job_is_discovered() -> None:
    found = [job for job in concat_sequences(JOBS) if job.name == "deploy.attention"]
    assert len(found) == 1
    assert isinstance(found[0], Job)
    assert (found[0].run, found[0].interval_seconds) == (jobs.sweep, 60.0)


def test_a_proposal_opens_one_record_per_person_to_ask(bench: Bench, published: MemoryPublisher) -> None:
    scene = bench.desk.scene
    target, device = bench.created(ask=[scene.reader.id, scene.writer.id])
    assert _records(bench, target) == []
    assert _mine(bench, scene.reader) == (0, 0)
    request = _propose(bench, target, device)
    ref = f"deploy:{target}:{request}"
    assert _records(bench, target) == sorted([(scene.reader.id, request), (scene.writer.id, request)])
    # told once each, as a frame of the web client too
    assert _told(bench) == sorted([(scene.reader.id, ref), (scene.writer.id, ref)])
    frames = [item for item in published.items() if item.frame == "notification"]
    assert {frame.data["kind"] for frame in frames} == {"deploy.attention"}
    assert len(frames) == 2
    # the person's record as the situation view lists it, with the link to the approval page
    [item] = _listed(bench, scene.reader)
    assert item == {
        "target": target,
        "request": request,
        "wg": bench.wg,
        "category": "needs_decision",
        "reason": "approval",
        "ref": ref,
        "link": f"/deploy/{target}/{request}",
        "since": item["since"],
        "not_after": item["not_after"],
    }
    # "Waiting for me" counts it like a task's decision; the admin is not asked and sees nothing
    assert _mine(bench, scene.reader) == (1, 1)
    assert _listed(bench, scene.admin) == []
    assert _mine(bench, scene.admin) == (0, 0)
    # the same proposal again, a run of the job and a status that names no request tell nobody again
    proposal_count = len(_told(bench))
    _sweep(bench)
    status = bench.post_entry("status", device, target, bench.status(target, device))
    assert status.status_code == 201
    assert len(_told(bench)) == proposal_count
    assert len(_records(bench, target)) == 2


def test_a_person_who_does_not_read_the_workgroup_gets_no_record(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created(ask=[scene.reader.id, scene.writer.id])
    _access(bench, scene.writer, 999)
    request = _propose(bench, target, device)
    assert _records(bench, target) == [(scene.reader.id, request)]
    assert [recipient for recipient, _ref in _told(bench)] == [scene.reader.id]


def test_a_target_that_asks_nobody_opens_no_record(bench: Bench) -> None:
    target, device = bench.created(ask=[])
    _propose(bench, target, device)
    assert _records(bench, target) == []
    assert _told(bench) == []


def test_a_newer_proposal_supersedes_the_older_request(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    first = _propose(bench, target, device)
    bench.hub.clock.advance(60)
    second = _propose(bench, target, device)
    assert _records(bench, target) == [(scene.reader.id, second)]
    assert _told(bench) == [
        (scene.reader.id, f"deploy:{target}:{first}"),
        (scene.reader.id, f"deploy:{target}:{second}"),
    ]
    assert [item["request"] for item in _listed(bench, scene.reader)] == [second]


def test_a_deployed_status_ends_the_record(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    request = _propose(bench, target, device)
    # a status that names another request leaves it open
    other = bench.post_entry("status", device, target, bench.status(target, device, deployed="ab" * 32))
    assert other.status_code == 201
    assert _records(bench, target) == [(scene.reader.id, request)]
    deployed = bench.post_entry("status", device, target, bench.status(target, device, deployed=request))
    assert deployed.status_code == 201
    assert _records(bench, target) == []
    assert _listed(bench, scene.reader) == []
    assert _mine(bench, scene.reader) == (0, 0)
    # the job does not bring it back
    _sweep(bench)
    assert _records(bench, target) == []
    assert len(_told(bench)) == 1


def test_the_job_ends_an_expired_record(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    _propose(bench, target, device, hours=1)
    bench.hub.clock.advance(3600 + 1)
    # hidden at once, removed by the job
    assert _listed(bench, scene.reader) == []
    assert _mine(bench, scene.reader) == (0, 0)
    assert len(_records(bench, target)) == 1
    _sweep(bench)
    assert _records(bench, target) == []
    assert len(_told(bench)) == 1


def test_a_retired_target_ends_its_records(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    _propose(bench, target, device)
    retired = scene.writer.browser.post(f"/v1/deploy-targets/{target}/retire", json={})
    assert retired.status_code == 200, retired.text
    assert _records(bench, target) == []
    _sweep(bench)
    assert _records(bench, target) == []
    assert _listed(bench, scene.reader) == []


def test_the_people_to_ask_follow_a_change(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    request = _propose(bench, target, device)
    ref = f"deploy:{target}:{request}"
    bench.hub.clock.advance(1)
    changed = scene.writer.browser.put(
        f"/v1/deploy-targets/{target}/ask", json={"ask": [scene.writer.id], "expected_version": 1}
    )
    assert changed.status_code == 200, changed.text
    assert _records(bench, target) == [(scene.writer.id, request)]
    assert _told(bench) == [(scene.reader.id, ref), (scene.writer.id, ref)]  # the reader first, then the new person
    # asked again: the record comes back, the person is not told a second time
    again = scene.writer.browser.put(
        f"/v1/deploy-targets/{target}/ask", json={"ask": [scene.writer.id, scene.reader.id], "expected_version": 2}
    )
    assert again.status_code == 200, again.text
    assert len(_records(bench, target)) == 2
    assert _told(bench) == [(scene.reader.id, ref), (scene.writer.id, ref)]  # the reader first, then the new person


def test_a_person_who_leaves_the_workgroup_leaves_the_attention(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    # the job looks at the records page by page: pages of one record make it follow its cursor
    monkeypatch.setattr(attention, "LOST_PAGE", 1)
    scene = bench.desk.scene
    target, device = bench.created()
    request = _propose(bench, target, device)
    assert _mine(bench, scene.reader) == (1, 1)
    _access(bench, scene.reader, 999)
    # the record is no longer readable at once - neither listed nor counted while it still stands - and the job ends it
    assert _records(bench, target) == [(scene.reader.id, request)]
    assert _listed(bench, scene.reader) == []
    assert _mine(bench, scene.reader) == (0, 0)
    _sweep(bench)
    assert _records(bench, target) == []
    # back in the workgroup: the job derives the record again, and nobody is told twice
    _access(bench, scene.reader, None)
    _sweep(bench)
    assert _records(bench, target) == [(scene.reader.id, request)]
    assert _told(bench) == [(scene.reader.id, f"deploy:{target}:{request}")]
    assert [item["request"] for item in _listed(bench, scene.reader)] == [request]


def test_the_list_pages_and_refuses_strangers(bench: Bench) -> None:
    scene = bench.desk.scene
    made = [bench.created() for _ in range(3)]
    requests = []
    for target, device in made:
        requests.append(_propose(bench, target, device))
        bench.hub.clock.advance(1)
    org = scene.org
    first = scene.reader.browser.get(f"/v1/orgs/{org}/deploy-attention", params={"limit": "2"}).json()
    assert [item["request"] for item in first["items"]] == requests[:2]
    rest = scene.reader.browser.get(
        f"/v1/orgs/{org}/deploy-attention", params={"limit": "2", "before": first["next_before"]}
    ).json()
    assert ([item["request"] for item in rest["items"]], rest["next_before"]) == (requests[2:], None)
    stranger = scene.stranger.browser.get(f"/v1/orgs/{org}/deploy-attention")
    assert stranger.status_code == 404
    # an empty value is a value outside its form, never a parameter left out; a number with more digits than Python
    # converts and a cursor whose time no date holds are refused as well, never a failure
    far = [json.dumps({"at": at, "id": str(uuid7())}, separators=(",", ":")) for at in (10**100, 10**400)]
    cursors = [("before", b64u_encode(text.encode())) for text in far]
    for name, value in (("limit", ""), ("limit", "1" * 5000), ("before", ""), *cursors):
        refused = scene.reader.browser.get(
            f"/v1/orgs/{org}/deploy-attention", params={name: value}, extensions={"contract": False}
        )
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), (name, len(value))


def _total(bench: Bench, person: Actor, **params: str) -> tuple[int, int]:
    """`(rows, total)` of a page of the person's list."""
    response = person.browser.get(f"/v1/orgs/{bench.desk.scene.org}/deploy-attention", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    return len(body["items"]), body["total"]


def test_the_total_is_the_same_on_every_page_and_counts_what_the_pages_list(bench: Bench) -> None:
    scene = bench.desk.scene
    assert _total(bench, scene.reader) == (0, 0)  # an empty list answers its total as well
    for hours in (24, 24, 1):
        target, device = bench.created()
        _propose(bench, target, device, hours=hours)
        bench.hub.clock.advance(1)
    assert _total(bench, scene.reader, limit="2") == (2, 3)
    url = f"/v1/orgs/{scene.org}/deploy-attention"
    first = scene.reader.browser.get(url, params={"limit": "2"}).json()
    assert _total(bench, scene.reader, limit="2", before=first["next_before"]) == (1, 3)
    # a cursor behind the last record: no row, the same total
    beyond = encode_cursor(bench.hub.clock() + timedelta(hours=1), UUID(uuid7()))
    assert _total(bench, scene.reader, before=beyond) == (0, 3)
    # a record that expired before the job ended it is in neither
    bench.hub.clock.advance(3600)
    assert _total(bench, scene.reader) == (2, 2)
    assert _mine(bench, scene.reader) == (2, 2)


def test_the_total_counts_only_the_caller_s_records_in_workgroups_the_caller_reads(bench: Bench) -> None:
    scene = bench.desk.scene
    shared, device = bench.created(ask=[scene.reader.id, scene.writer.id])
    _propose(bench, shared, device)
    target, device = bench.created(ask=[scene.writer.id])
    _propose(bench, target, device)
    assert _total(bench, scene.reader) == (1, 1)
    assert _total(bench, scene.writer) == (2, 2)
    assert _total(bench, scene.admin) == (0, 0)
    # the record still stands, the person no longer reads the workgroup: neither listed nor counted
    _access(bench, scene.reader, 999)
    assert len(_records(bench, shared)) == 2
    assert _total(bench, scene.reader) == (0, 0)


def test_the_total_is_bounded(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """`MINE_TOTAL_MAX` exactly, and one more for every count above it: "more than", never how many."""
    scene = bench.desk.scene
    contract = Path(__file__).resolve().parents[4] / "contracts/api/orgs-deploy-attention.response.json"
    maximum = json.loads(contract.read_text(encoding="utf-8"))["properties"]["total"]["maximum"]
    assert maximum == attention.MINE_TOTAL_MAX + 1
    monkeypatch.setattr(attention, "MINE_TOTAL_MAX", 2)
    for total in (1, 2, 3, 3):
        target, device = bench.created()
        _propose(bench, target, device)
        assert _total(bench, scene.reader, limit="1") == (1, total)


def test_the_notification_names_the_approval_page() -> None:
    target, request = uuid7(), "cd" * 32
    ref = attention.reference(target, request)
    assert view.detail("deploy.attention", ref) == {"target": target, "request": request}
    for broken in (None, f"deploy:{target}:{request[:-1]}", f"other:{target}:{request}", f"deploy:x:{request}"):
        assert view.detail("deploy.attention", broken) is None
    org = uuid7()
    assert view.target("deploy.attention", UUID(org), None, None, ref) == {
        "kind": "deploy",
        "org": org,
        "deploy_target": target,
        "request": request,
    }
    assert view.target("deploy.attention", UUID(org), None, None, "broken") == {"kind": "org", "org": org}
    assert sender.variant("deploy.attention", ref) == "deploy"
    assert sender._urgency("deploy") == "high"


def test_the_push_opens_the_approval_page() -> None:
    target, request = uuid7(), "ef" * 32
    row = SimpleNamespace(
        kind="deploy.attention",
        ref=attention.reference(target, request),
        org_id=UUID(uuid7()),
        task_id=None,
        id=UUID(uuid7()),
    )
    body = json.loads(sender.payload(row, "en", 1))
    assert (body["variant"], body["url"]) == ("deploy", f"/deploy/{target}/{request}")


def _stored(bench: Bench, target: str, seq: int, *, kind: str, request: str, received: Any) -> None:
    """One mailbox row as `append` stores it, with the `received_at` an overlapping append may give it."""
    not_after = bench.hub.clock() + timedelta(hours=1) if kind == "proposal" else None
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, deployed,"
            " entry, received_at) SELECT id, %s, %s, org_id, wg_id, %s, %s, %s, %s, '{}', %s"
            " FROM hub.deploy_target WHERE id = %s",
            (
                seq,
                uuid7(),
                kind,
                request if kind == "proposal" else None,
                not_after,
                request if kind == "status" else None,
                received,
                target,
            ),
        )


def test_the_mailbox_order_decides_not_the_receive_time(bench: Bench) -> None:
    """Two overlapping appends may store a higher `seq` with an earlier `received_at` (the time is read before the
    target's row lock): the newest proposal and a later status are those of the higher `seq`."""
    scene = bench.desk.scene
    target, _device = bench.created()
    now = bench.hub.clock()
    first, second = "a1" * 32, "b2" * 32
    _stored(bench, target, 1, kind="proposal", request=first, received=now)
    _stored(bench, target, 2, kind="proposal", request=second, received=now - timedelta(seconds=1))
    with bench.hub.pool.connection() as connection, connection.transaction():
        attention.refresh(connection, UUID(target), now)
    assert _records(bench, target) == [(scene.reader.id, second)]
    # a status after it in the mailbox's order ends it, also with an earlier receive time
    _stored(bench, target, 3, kind="status", request=second, received=now - timedelta(seconds=2))
    with bench.hub.pool.connection() as connection, connection.transaction():
        attention.refresh(connection, UUID(target), now)
    assert _records(bench, target) == []


def test_a_long_status_history_is_not_read_for_the_open_request(bench: Bench, owner: psycopg.Connection[Any]) -> None:
    """The look for a target's open request (`attention.open_request`), which every status append, ask, retirement and
    the job run, reads one range of the index `deploy_entry_proposal` and one of `deploy_entry_deployed`, not the
    target's history: here 1,000 statuses after the newest proposal that name no request, and another target with 1,000
    statuses and no proposal. The proposal stays the open request until a status names it."""
    target, _device = bench.created()
    silent, _other = bench.created()
    now, request = bench.hub.clock(), "ab" * 32
    _stored(bench, target, 1, kind="proposal", request=request, received=now)
    owner.execute(
        "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, deployed, entry,"
        " received_at) SELECT t.id, 1 + s, gen_random_uuid(), t.org_id, t.wg_id, 'status', NULL, NULL, '', '{}', %s"
        " FROM hub.deploy_target t, generate_series(1, 1000) s WHERE t.id = ANY(%s::uuid[])",
        (now, [target, silent]),
    )
    owner.execute("ANALYZE hub.deploy_entry")
    named = (f"(target_id = '{target}'", f"(deployed = '{request}'", "(seq > '1'")
    looks: tuple[tuple[str, tuple[Any, ...], str, tuple[str, ...]], ...] = (
        (attention._NEWEST_PROPOSAL, (target,), "deploy_entry_proposal", named[:1]),
        (attention._NEWEST_PROPOSAL, (silent,), "deploy_entry_proposal", (f"(target_id = '{silent}'",)),
        (attention._DEPLOYED, (target, 1, request), "deploy_entry_deployed", named),
    )
    with bench.hub.pool.connection() as connection:
        for sql, params, index, key in looks:
            plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {sql}", params).fetchall())
            assert index in plan, plan
            # by its whole key: by less of it the look would read other targets' entries or the target's history
            [condition] = [line for line in plan.splitlines() if "Index Cond: " in line]
            assert all(part in condition for part in key), plan
        assert connection.execute(attention._NEWEST_PROPOSAL, (silent,)).fetchone() is None
        found = connection.execute(attention._NEWEST_PROPOSAL, (target,)).fetchone()
        assert found is not None
        assert found[:2] == (1, request)
        assert connection.execute(attention._DEPLOYED, (target, 1, request)).fetchone() is None
    _stored(bench, target, 1002, kind="status", request=request, received=now)
    with bench.hub.pool.connection() as connection:
        assert connection.execute(attention._DEPLOYED, (target, 1, request)).fetchone() is not None


def test_an_unknown_target_derives_nothing(bench: Bench) -> None:
    """`refresh` of a target the hub does not know writes no record and no notification."""
    count = "SELECT count(*) FROM hub.deploy_attention"
    with bench.hub.pool.connection() as connection:
        records = connection.execute(count).fetchone()
    told = _told(bench)
    with bench.hub.pool.connection() as connection, connection.transaction():
        assert attention.refresh(connection, UUID(uuid7()), bench.hub.clock()) == []
    with bench.hub.pool.connection() as connection:
        assert connection.execute(count).fetchone() == records
    assert _told(bench) == told


def test_the_job_derives_a_lost_record(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created()
    request = _propose(bench, target, device)
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.deploy_attention WHERE target_id = %s", (target,))
    assert _sweep(bench) == 0
    assert _records(bench, target) == [(scene.reader.id, request)]
    assert len(_told(bench)) == 1


@pytest.mark.parametrize("page", [1, 2, 3, 200])
def test_the_job_looks_at_every_open_proposal_page_by_page(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """The look follows its cursor over proposals that expire at the same moment, over two of one target with the same
    expiry and to a later expiry, at every page size, also when the last page is full; an expired proposal and one that
    expires at this moment are not in it."""
    monkeypatch.setattr(attention, "OPEN_PAGE", page)
    now = bench.hub.clock()
    same = [bench.created()[0] for _ in range(4)]
    for target in same:
        _stored(bench, target, 1, kind="proposal", request="a1" * 32, received=now)
    _stored(bench, same[0], 2, kind="proposal", request="b2" * 32, received=now)
    with bench.hub.pool.connection() as connection:
        assert attention.due(connection, now) == sorted(UUID(target) for target in same)
    bench.hub.clock.advance(60)
    later = bench.created()[0]
    _stored(bench, later, 1, kind="proposal", request="c3" * 32, received=now)
    with bench.hub.pool.connection() as connection:
        assert attention.due(connection, now) == sorted(UUID(target) for target in (*same, later))
        assert attention.due(connection, now + timedelta(hours=1)) == [UUID(later)]
        assert attention.due(connection, now + timedelta(hours=1, seconds=60)) == []
