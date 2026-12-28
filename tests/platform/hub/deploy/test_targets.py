"""U-HUB-deploy (targets): the deploy targets of a workgroup at the hub (ADR-849 section 4, 03-api.md section 4.21).

A member with write access creates a target from public keys and a body sealed under the workgroup key, members who
read the workgroup list and read it, a writer changes the people to ask (a new version, the old one kept) and retires
it (a mark, never a delete). Readers cannot write, strangers see nothing, the record's epoch and author are checked,
and the audit names no label or text.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import scope
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import targets
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.deploy.support import BODY_LABEL, Bench, Device


def _error(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["error"]


def test_a_writer_creates_and_members_read_the_target(bench: Bench) -> None:
    scene = bench.desk.scene
    target, device = bench.created(scene.writer)
    listed = scene.reader.browser.get(f"/v1/workgroups/{bench.wg}/deploy-targets")
    assert listed.status_code == 200, listed.text
    [shown] = listed.json()["targets"]
    assert listed.json()["more"] is False
    assert (shown["id"], shown["wg"], shown["device_sig"], shown["ask"], shown["version"]) == (
        target,
        bench.wg,
        device.key_line,
        [scene.reader.id],
        1,
    )
    assert (shown["created_by"], shown["retired_at"]) == (scene.writer.id, None)
    one = scene.reader.browser.get(f"/v1/deploy-targets/{target}")
    assert one.status_code == 200, one.text
    assert one.json()["target"] == shown
    # the stored record is the one the browser sent; the hub stores no label in the clear
    assert shown["record"]["header"]["id"] == target
    stored = bench.rows("SELECT header_text, ct FROM hub.deploy_target WHERE id = %s", target)
    assert BODY_LABEL not in str(stored)
    audit = bench.desk.audit("deploy.target")
    assert [row[5] for row in audit] == [{"target": target, "wg": bench.wg, "action": "created", "by": scene.writer.id}]
    assert BODY_LABEL not in str(bench.rows("SELECT detail FROM hub.audit"))


def test_the_same_create_again_is_a_repeat_and_another_with_the_id_a_conflict(bench: Bench) -> None:
    scene = bench.desk.scene
    device = Device()
    target = uuid7()
    response, _, _ = bench.create(scene.writer, device, target=target)
    assert response.status_code == 200, response.text
    body = response.request.content
    again = scene.writer.browser.post(
        f"/v1/workgroups/{bench.wg}/deploy-targets", content=body, headers={"Content-Type": "application/json"}
    )
    assert again.status_code == 200, again.text
    other, _, _ = bench.create(scene.writer, Device(), target=target)
    assert _error(other) == (409, "id_conflict")
    assert len(bench.desk.audit("deploy.target")) == 1


def test_only_writers_create_and_the_record_must_fit(bench: Bench) -> None:
    scene = bench.desk.scene
    response, _, _ = bench.create(scene.reader)
    assert _error(response) == (403, "forbidden")
    response, _, _ = bench.create(scene.stranger, wg=bench.wg)
    assert response.status_code in (403, 404)
    # the record's epoch is the workgroup key's current one
    stale, _, _ = bench.create(scene.writer, epoch=2)
    assert _error(stale) == (400, "epoch_stale")
    # the header names the caller as its author and the path's workgroup
    target = uuid7()
    record = bench.sealed(scene.writer, target, header_author=scene.admin.id)
    body = {
        "record": record,
        "device_sig": Device().key_line,
        "device_kem": "A" * 43,
        "reader_kem": "A" * 43,
        "ask": [],
    }
    foreign = scene.writer.browser.post(f"/v1/workgroups/{bench.wg}/deploy-targets", json=body)
    assert _error(foreign) == (400, "header_invalid")
    # a record another member signed does not verify under the caller's identity
    signed_by_admin = {**body, "record": bench.sealed(scene.admin, target)}
    stolen = scene.writer.browser.post(f"/v1/workgroups/{bench.wg}/deploy-targets", json=signed_by_admin)
    assert _error(stolen) == (401, "signature_invalid")
    # the people to ask read the workgroup
    asked, _, _ = bench.create(scene.writer, ask=[scene.stranger.id])
    assert _error(asked) == (400, "request_invalid")
    assert asked.json()["detail"] == {"pointers": ["/ask"]}
    assert bench.rows("SELECT count(*) FROM hub.deploy_target") == [(0,)]


def test_a_stranger_reads_nothing(bench: Bench) -> None:
    scene = bench.desk.scene
    target, _ = bench.created(scene.writer)
    assert _error(scene.stranger.browser.get(f"/v1/deploy-targets/{target}")) == (404, "not_found")
    assert _error(scene.stranger.browser.get(f"/v1/workgroups/{bench.wg}/deploy-targets")) == (404, "not_found")
    assert _error(scene.stranger.browser.get(f"/v1/deploy-targets/{target}/entries")) == (404, "not_found")


def test_the_people_to_ask_change_as_a_new_version(bench: Bench) -> None:
    scene = bench.desk.scene
    target, _ = bench.created(scene.writer)
    path = f"/v1/deploy-targets/{target}/ask"
    changed = scene.admin.browser.put(path, json={"ask": [scene.reader.id, scene.writer.id], "expected_version": 1})
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"version": 2}
    repeat = scene.admin.browser.put(path, json={"ask": [scene.reader.id, scene.writer.id], "expected_version": 1})
    assert repeat.json() == {"version": 2}
    stale = scene.admin.browser.put(path, json={"ask": [], "expected_version": 1})
    assert _error(stale) == (409, "version_conflict")
    assert _error(scene.reader.browser.put(path, json={"ask": [], "expected_version": 2})) == (403, "forbidden")
    shown = scene.reader.browser.get(f"/v1/deploy-targets/{target}").json()["target"]
    assert (shown["ask"], shown["version"], shown["updated_by"]) == (
        [scene.reader.id, scene.writer.id],
        2,
        scene.admin.id,
    )
    # the old value is kept (E-66)
    kept = bench.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'deploy_target' AND row_key->>'id' = %s", target
    )
    assert kept[0][0] >= 1
    actions = [row[5]["action"] for row in bench.desk.audit("deploy.target")]
    assert actions == ["created", "people_changed"]


def test_a_retired_target_keeps_its_row_and_takes_no_more_changes(bench: Bench) -> None:
    scene = bench.desk.scene
    target, _ = bench.created(scene.writer)
    assert _error(scene.reader.browser.post(f"/v1/deploy-targets/{target}/retire", json={})) == (403, "forbidden")
    retired = scene.writer.browser.post(f"/v1/deploy-targets/{target}/retire", json={})
    assert retired.status_code == 200, retired.text
    again = scene.writer.browser.post(f"/v1/deploy-targets/{target}/retire", json={})
    assert _error(again) == (404, "not_found")
    ask = scene.writer.browser.put(f"/v1/deploy-targets/{target}/ask", json={"ask": [], "expected_version": 1})
    assert _error(ask) == (404, "not_found")
    shown = scene.reader.browser.get(f"/v1/deploy-targets/{target}").json()["target"]
    assert shown["retired_at"] is not None
    assert bench.rows("SELECT retired_by::text FROM hub.deploy_target WHERE id = %s", target) == [(scene.writer.id,)]
    assert [row[5]["action"] for row in bench.desk.audit("deploy.target")] == ["created", "retired"]


def test_the_list_pages_newest_first(bench: Bench) -> None:
    scene = bench.desk.scene
    made = [bench.created(scene.writer)[0] for _ in range(3)]
    first = scene.reader.browser.get(f"/v1/workgroups/{bench.wg}/deploy-targets", params={"limit": "2"}).json()
    assert [item["id"] for item in first["targets"]] == sorted(made, reverse=True)[:2]
    assert first["more"] is True
    before = first["targets"][-1]["id"]
    rest = scene.reader.browser.get(
        f"/v1/workgroups/{bench.wg}/deploy-targets", params={"limit": "2", "before": before}
    ).json()
    assert ([item["id"] for item in rest["targets"]], rest["more"]) == ([min(made)], False)


def test_the_page_and_its_total_see_the_same_targets(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """A target created between the page and the count is in neither. Red without the snapshot: the total named four."""
    scene = bench.desk.scene
    for _ in range(3):
        bench.created(scene.writer)
    original = targets.total

    def late(connection: Any, wg: Any) -> int:
        monkeypatch.setattr(targets, "total", original)
        bench.created(scene.writer)
        return original(connection, wg)

    monkeypatch.setattr(targets, "total", late)
    path = f"/v1/workgroups/{bench.wg}/deploy-targets"
    counted = [scene.reader.browser.get(path, params={"limit": "1", "total": "true"}).json()["total"] for _ in range(2)]
    assert counted == [3, 4]


def test_a_page_holds_the_first_people_and_says_how_many_a_target_asks(bench: Bench) -> None:
    """contracts/changes/LISTS-REST.md. Red without the change: the parameter was refused."""
    scene = bench.desk.scene
    people = [scene.reader.id, scene.writer.id]
    made, _ = bench.created(scene.writer, ask=people)
    path = f"/v1/workgroups/{bench.wg}/deploy-targets"

    def read(**params: str) -> dict[str, Any]:
        answer = scene.reader.browser.get(path, params=params)
        assert answer.status_code == 200, answer.text
        return dict(answer.json()["targets"][0])

    whole = read()
    assert (whole["id"], whole["ask"]) == (made, people)
    assert "ask_total" not in whole
    assert read(people="1") == {**whole, "ask": people[:1], "ask_total": 2}
    assert read(people="20") == {**whole, "ask_total": 2}
    for value in ("0", "21", "all"):
        refused = scene.reader.browser.get(path, params={"people": value}, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


def test_the_number_of_people_is_kept_when_they_are_written(bench: Bench) -> None:
    """KONZEPT E-101, migration 20261228124942_deploy_target_ask_total: the row holds the number, whatever a writer
    sends for it, and the page shows the row's number. Red without the change: the row held none and the page counted
    the people on every read."""
    scene = bench.desk.scene
    made, _ = bench.created(scene.writer, ask=[scene.reader.id, scene.writer.id])
    kept = "SELECT ask_total FROM hub.deploy_target WHERE id = %s"
    assert bench.rows(kept, made) == [(2,)]
    sent = "UPDATE hub.deploy_target SET ask_total = 9 WHERE id = %s RETURNING ask_total"
    assert bench.rows(sent, made) == [(2,)]
    path = f"/v1/deploy-targets/{made}/ask"
    changed = scene.admin.browser.put(path, json={"ask": [scene.reader.id], "expected_version": 1})
    assert changed.status_code == 200, changed.text
    assert bench.rows(kept, made) == [(1,)]
    emptied = scene.admin.browser.put(path, json={"ask": [], "expected_version": 2})
    assert emptied.status_code == 200, emptied.text
    assert bench.rows(kept, made) == [(0,)]
    now = bench.hub.clock()
    stored = targets.Target(
        id=UUID(made),
        org_id=UUID(made),
        wg_id=UUID(bench.wg),
        device_sig="",
        device_kem=b"",
        reader_kem=b"",
        ask=(UUID(scene.reader.id),),
        version=1,
        epoch=1,
        header_text="{}",
        ct=b"",
        sig=b"",
        created_by=UUID(scene.writer.id),
        created_at=now,
        updated_by=UUID(scene.writer.id),
        updated_at=now,
        retired_by=None,
        retired_at=None,
        ask_total=7,
    )
    assert targets.view(stored, people=1)["ask_total"] == 7


def test_the_first_page_names_the_total_when_asked(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """contracts/changes/LISTS-RELEASE.md. Red without the change: the parameter was refused."""
    scene = bench.desk.scene
    path = f"/v1/workgroups/{bench.wg}/deploy-targets"

    def read(**params: str) -> dict[str, Any]:
        answer = scene.reader.browser.get(path, params=params)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    assert read(total="true") == {"targets": [], "more": False, "total": 0}
    made = [bench.created(scene.writer)[0] for _ in range(3)]
    retired = scene.writer.browser.post(f"/v1/deploy-targets/{made[0]}/retire", json={})
    assert retired.status_code == 200, retired.text
    first = read(limit="2", total="true")
    assert (len(first["targets"]), first["more"], first["total"]) == (2, True, 3)  # the retired one counts
    assert read(limit="3", total="true")["total"] == 3
    assert "total" not in read(limit="2")
    assert "total" not in read(limit="2", total="true", before=first["targets"][-1]["id"])
    monkeypatch.setattr(targets, "TOTAL_MAX", 1)
    assert read(limit="1", total="true")["total"] == 2  # more than the bound, not how many
    for value in ("yes", ""):
        refused = scene.reader.browser.get(path, params={"total": value}, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["detail"]["pointers"]) == (400, ["/total"]), value
    for name, value in (("limit", ""), ("limit", "1" * 4301), ("before", "")):
        refused = scene.reader.browser.get(path, params={name: value}, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), (name, value[:9])


def test_a_session_agent_neither_creates_targets_nor_signs() -> None:
    """ADR-849 section 3: sessions and automation never sign; the target's keys stay with the person (ADR-1750 G1)."""
    for path in ("/v1/workgroups/{wg}/deploy-targets", "/v1/deploy-targets/{id}/signatures"):
        assert scope.agent_allowed("POST", path, "browser", scope.ACTIVE)
        assert not scope.agent_allowed("POST", path, "browser", scope.ACTIVE, in_session=True)
