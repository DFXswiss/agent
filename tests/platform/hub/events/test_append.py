"""U-HUB-events (append): `POST /v1/events` and `append_events` - E1-E9 at the hub, the grace period of E6 with the
fake clock, idempotency and conflicts, batch atomicity, the stored columns, the audit row, frames, hints and the
signal `event.appended` (03-api.md section 4.4, 04-crypto.md sections 4.3, 5.12, 6.4, 02-data-model.md 2.3)."""

from __future__ import annotations

import copy
import json
import secrets
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contentfree
from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import RUNNING_OPERATION_STATES
from agent_hub.billing.outbox import PROMPT_OF_PERSON
from agent_hub.crypto import event as event_format
from agent_hub.crypto import signed
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.device.tasks import _TASK_COLUMNS as DEVICE_TASK_COLUMNS
from agent_hub.errors import HubError
from agent_hub.events.store import (
    CONTENT_FREE_KINDS,
    CONTENT_FREE_REF,
    SESSION_KINDS,
    TASK_KINDS,
    append_events,
    content_free,
)
from agent_hub.modes.choice import _created_by
from agent_hub.notifications.rules import waiting_rule
from agent_hub.sessions.prompts import task_prompts
from agent_hub.sessions.rows import TASK_COLUMNS, TASK_FIELDS
from agent_hub.stream.publish import Audience, MemoryPublisher
from agent_hub.tasks import completion
from agent_hub.tasks.completion import COMPLETE_TYPE, IDLE
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id

Json = dict[str, Any]
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"


def _error(response: Any) -> tuple[int, Json]:
    return response.status_code, response.json()


def _rotate_wg(scene: Scene) -> None:
    """Rotate the workgroup to epoch 2 (receipt time = the hub clock now)."""
    draft, admin = scene.draft, scene.admin
    draft.add("rotate", admin, scope="wg", scope_id=scene.wg, epoch=2)
    readers = [admin, scene.writer, scene.reader, scene.device, scene.other_device]
    response = draft.post(admin, draft.wraps(admin, "wg", scene.wg, 2, readers))
    assert response.status_code == 200, response.text


def test_post_stores_every_event_with_its_columns(scene: Scene, published: MemoryPublisher, emitted: list[Any]) -> None:
    task = scene.new_task()
    profile = scene.org_event(scene.admin)
    prompt = scene.prompt(scene.writer, task)
    entry = new_id()
    board = scene.wg_event(scene.writer, "whiteboard.entry", ref=entry)
    response = scene.post(scene.writer, prompt, board, notify=[False, True])
    assert response.status_code == 200, response.text
    assert response.json() == {
        "results": [
            {"id": prompt["header"]["id"], "scope_id": scene.wg, "scope_seq": 1, "replayed": False},
            {"id": board["header"]["id"], "scope_id": scene.wg, "scope_seq": 2, "replayed": False},
        ]
    }
    assert scene.post(scene.admin, profile).json()["results"][0]["scope_seq"] == 4  # 3 genesis profiles
    row = scene.rows(
        "SELECT scope, org_id::text, wg_id::text, task_id::text, session_id, author_id::text, author_kind, kind, ref,"
        " epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq, received_at"
        " FROM hub.event WHERE id = %s",
        prompt["header"]["id"],
    )[0]
    header = prompt["header"]
    assert row[:10] == ("wg", scene.org, scene.wg, task, None, scene.writer.id, "user", "prompt", "", 1)
    assert format_time(row[10]) == header["ts"]
    assert row[11] == header["lh"]
    assert row[12] == canonical(header).decode("ascii")
    assert (bytes(row[13]), bytes(row[14])) == (b64u_decode(prompt["ct"]), b64u_decode(prompt["sig"]))
    assert row[15] == len(b64u_decode(prompt["ct"]))
    assert (row[16], row[17], row[18]) == (None, None, scene.world.hub.clock())
    assert scene.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", scene.wg) == [(2,)]
    audit = scene.rows(
        "SELECT actor_kind, actor_id::text, result, org_id::text, wg_id::text, task_id::text, target_kind,"
        " target_id, detail, event_id::text FROM hub.audit WHERE action = 'event.append' AND event_id = %s",
        prompt["header"]["id"],
    )
    ct_bytes = len(b64u_decode(prompt["ct"]))
    assert audit == [
        (
            "user",
            scene.writer.id,
            "ok",
            scene.org,
            scene.wg,
            task,
            "event",
            prompt["header"]["id"],
            {"kind": "prompt", "scope": "wg", "scope_seq": 1, "ct_bytes": ct_bytes},
            prompt["header"]["id"],
        )
    ]
    frames = [(item.audience, item.frame, dict(item.data)) for item in published.items()]
    org = Audience("org", uuid.UUID(scene.org))
    assert (org, "event", {"scope_id": scene.wg, "scope_seq": 1, "event": prompt}) in frames
    hints = sorted((item.audience.id, item.data["scope_seq"]) for item in published.items() if item.frame == "events")
    devices = sorted([uuid.UUID(scene.device.id), uuid.UUID(scene.other_device.id)])
    # wg events reach both assigned devices; the org profile reaches them too (they read the org scope)
    assert hints == sorted([(d, 1) for d in devices] + [(d, 2) for d in devices] + [(d, 4) for d in devices])
    assert [ids["notify"] for _name, ids in emitted] == [0, 1, 0]
    first = emitted[0][1]
    assert first == {
        "event_id": uuid.UUID(prompt["header"]["id"]),
        "org_id": uuid.UUID(scene.org),
        "scope": "wg",
        "scope_id": uuid.UUID(scene.wg),
        "scope_seq": 1,
        "kind": "prompt",
        "author_id": uuid.UUID(scene.writer.id),
        "notify": 0,
        "wg_id": uuid.UUID(scene.wg),
        "task_id": uuid.UUID(task),
    }
    assert emitted[1][1]["ref"] == entry


def test_device_events_with_origin_and_hints_skip_the_author(scene: Scene, published: MemoryPublisher) -> None:
    task, session = scene.start_session()
    event = scene.session_event(scene.device, session)
    params = scene.wg_event(scene.device, "operation.params", ref=new_id())
    stored, second = scene.append(scene.device, event, params, origin_seqs=[7, 8])
    assert second.scope_seq == 2
    assert (stored.scope_seq, stored.task_id, stored.session_id) == (1, task, session)
    assert stored.devices == frozenset({scene.other_device.id})
    row = scene.rows("SELECT author_kind, origin_device_id::text, origin_seq FROM hub.event WHERE id = %s", stored.id)
    assert row == [("device", scene.device.id, 7)]
    audit = "SELECT actor_kind, device_id::text, action FROM hub.audit WHERE event_id = %s"
    # the session's own output gets no row of its own: the audit job summarises it (ADR-063 section 4)
    assert scene.rows(audit, stored.id) == []
    assert scene.rows(audit, second.id) == [("device", scene.device.id, "event.append")]
    with pytest.raises(ValueError, match="one origin_seq"):
        scene.append(scene.device, event, origin_seqs=[9, 10])


@pytest.mark.parametrize("kind", ["session.terminal", "session.screen", "session.video"])
def test_a_recording_is_refused_and_never_stored(scene: Scene, published: MemoryPublisher, kind: str) -> None:
    """E-46: the hub accepts text only - an event of a recording kind is `kind_not_allowed`, nothing is stored or
    announced."""
    _task, session = scene.start_session()
    with pytest.raises(HubError) as refused:
        scene.append(scene.device, scene.session_event(scene.device, session, kind))
    assert refused.value.code == "kind_not_allowed"
    assert scene.rows("SELECT count(*) FROM hub.event WHERE kind = %s", kind) == [(0,)]
    assert published.items() == []


@pytest.mark.parametrize("kind", sorted(CONTENT_FREE_KINDS))
@pytest.mark.parametrize("ref", ["", "content-free:0", "x"])
def test_a_tool_or_file_event_without_the_runners_mark_is_refused(
    scene: Scene, published: MemoryPublisher, kind: str, ref: str
) -> None:
    """Check 6a, the owner's decision of 2026-12-12: the hub stores no copy of code or of file contents. It cannot read
    the sealed body, so an event of a runner that does not state that it reduced the body (header `ref`
    `content-free:1`) is `409 client_outdated`; nothing is stored or announced."""
    _task, session = scene.start_session()
    with pytest.raises(HubError) as refused:
        scene.append(scene.device, scene.session_event(scene.device, session, kind, ref=ref))
    assert (refused.value.code, refused.value.status) == ("client_outdated", 409)
    assert scene.rows("SELECT count(*) FROM hub.event WHERE kind = %s", kind) == [(0,)]
    assert published.items() == []


@pytest.mark.parametrize("kind", sorted(CONTENT_FREE_KINDS))
def test_a_tool_or_file_event_with_the_runners_mark_is_stored_and_other_kinds_need_none(
    scene: Scene, kind: str
) -> None:
    _task, session = scene.start_session()
    stored, output = scene.append(
        scene.device,
        scene.session_event(scene.device, session, kind),  # the helper sets the mark for these kinds
        scene.session_event(scene.device, session),
    )
    assert scene.rows("SELECT kind, ref FROM hub.event WHERE id = %s", stored.id) == [(kind, CONTENT_FREE_REF)]
    assert scene.rows("SELECT ref FROM hub.event WHERE id = %s", output.id) == [("",)]
    content_free({"kind": "session.output", "ref": ""})  # no other kind needs the mark


def test_the_mark_is_the_contract_and_the_guest_rule() -> None:
    """The hub's kinds and mark are those of `contracts/events/kinds.json` (`receipt_ref`) and of the runner's
    reduction (`agent_guest.contentfree`, which the hub does not import)."""
    rows = json.loads((CONTRACTS / "events" / "kinds.json").read_text(encoding="utf-8"))["kinds"]
    marked = {row["kind"]: row["receipt_ref"] for row in rows if "receipt_ref" in row}
    assert marked == dict.fromkeys(CONTENT_FREE_KINDS, CONTENT_FREE_REF)
    assert (contentfree.KINDS, contentfree.MARK) == (CONTENT_FREE_KINDS, CONTENT_FREE_REF)


def test_a_text_message_of_a_local_session_is_no_longer_taken(scene: Scene, published: MemoryPublisher) -> None:
    """ADR-484: the local session is removed, so no route takes `session.input` any more; `POST /v1/events` refuses it
    with the pointer of its kind, and nothing is stored or announced."""
    _task, session = scene.start_session()
    event = scene.session_event(scene.writer, session, "session.input")
    response = scene.post(scene.writer, event, extensions={"contract": False})
    assert response.status_code == 400
    assert response.json()["error"] == "request_invalid"
    assert response.json()["detail"]["pointers"] == ["/events/0/event/header/kind"]
    assert scene.rows("SELECT count(*) FROM hub.event WHERE kind = 'session.input'") == [(0,)]
    assert published.items() == []


def test_notify_only_on_whiteboard_entries(scene: Scene) -> None:
    settings = scene.wg_event(scene.writer)
    assert _error(scene.post(scene.writer, settings, notify=[True])) == (400, {"error": "request_invalid"})
    edit = scene.wg_event(scene.writer, "whiteboard.edit", ref=new_id())
    assert _error(scene.post(scene.writer, edit, notify=[True])) == (400, {"error": "request_invalid"})
    assert scene.post(scene.writer, settings, notify=[False]).status_code == 200
    hub = scene.world.hub
    with hub.pool.connection() as connection, pytest.raises(ValueError, match="one flag"):
        append_events(connection, [settings], scene.writer.id, now=hub.clock(), root_key=b"", notify=[True, False])


# --- E1-E8 ------------------------------------------------------------------------------------------------------


def test_e1_e2_header_format(scene: Scene) -> None:
    extra = scene.org_event(scene.admin)
    extra["header"]["seq"] = 1
    assert _error(scene.post(scene.admin, extra, extensions={"contract": False})) == (
        400,
        {"error": "header_invalid"},
    )
    version = scene.org_event(scene.admin)
    version["header"]["v"] = 2
    assert _error(scene.post(scene.admin, version, extensions={"contract": False}))[1] == {"error": "header_invalid"}
    alg = scene.org_event(scene.admin)
    alg["header"]["alg"] = "A128GCM"
    assert _error(scene.post(scene.admin, alg, extensions={"contract": False}))[1] == {"error": "header_invalid"}
    no_sig = scene.org_event(scene.admin)
    del no_sig["sig"]
    assert _error(scene.post(scene.admin, no_sig, extensions={"contract": False}))[1] == {"error": "header_invalid"}
    beyond = scene.org_event(scene.admin, lh=scene.lh + 1)
    assert _error(scene.post(scene.admin, beyond)) == (400, {"error": "header_invalid"})


def test_author_must_be_the_caller(scene: Scene) -> None:
    event = scene.org_event(scene.admin)
    assert _error(scene.post(scene.writer, event)) == (403, {"error": "forbidden"})


def test_unknown_org_is_not_found(scene: Scene) -> None:
    lonely = scene.world.org(scene.stranger)
    lonely.genesis()
    event = lonely.event(scene.stranger, "org.profile", lh=0)
    assert _error(scene.post(scene.stranger, event)) == (404, {"error": "not_found"})


def test_e3_kind_matrix_and_header_rules(scene: Scene) -> None:
    hook = scene.wg_event(scene.writer, "session.hook", task=new_id(), session=new_id())
    assert _error(scene.post(scene.writer, hook)) == (400, {"error": "kind_not_allowed"})
    # a person writes the text log only of a local session they started (ADR-308 second revision, E7)
    output = scene.wg_event(scene.writer, "session.output", task=new_id(), session=new_id())
    assert _error(scene.post(scene.writer, output)) == (400, {"error": "author_not_writer"})
    in_wg = scene.wg_event(scene.admin, "org.profile")
    assert _error(scene.post(scene.admin, in_wg)) == (400, {"error": "kind_not_allowed"})
    foreign_ref = scene.org_event(scene.writer, "member.profile", ref=scene.admin.id)
    assert _error(scene.post(scene.writer, foreign_ref)) == (400, {"error": "header_invalid"})
    prompt_with_session = scene.prompt(scene.writer, new_id(), session=new_id())
    assert _error(scene.post(scene.writer, prompt_with_session)) == (400, {"error": "header_invalid"})
    assert (
        scene.post(scene.writer, scene.org_event(scene.writer, "member.profile", ref=scene.writer.id)).status_code
        == 200
    )


@pytest.mark.parametrize("kind", sorted(TASK_KINDS))
def test_a_task_bound_event_names_a_task_of_its_workgroup(scene: Scene, kind: str) -> None:
    """Check 7: a `prompt`, `task.meta`, `task.fields`, `task.agent_name` or `task.worklog` (the note of a work log,
    ADR-906 section 9) is stored only for a task of the event's own workgroup; a task of another workgroup and an
    unknown task are `header_invalid`, on `POST /v1/events` and on every other way into the store, and nothing is
    stored."""
    assert {"prompt", "task.meta", "task.fields", "task.agent_name", "task.worklog"} == TASK_KINDS
    elsewhere = scene.new_task(wg=scene.draft.default_wg)
    extra = {"ref": new_id()} if kind == "task.worklog" else {}
    for task in (elsewhere, new_id()):
        event = scene.wg_event(scene.writer, kind, task=task, **extra)
        assert _error(scene.post(scene.writer, event)) == (400, {"error": "header_invalid"})
        with pytest.raises(HubError) as refused:
            scene.append(scene.writer, event)
        assert refused.value.code == "header_invalid"
    assert scene.rows("SELECT count(*) FROM hub.event WHERE kind = %s", kind) == [(0,)]
    own = scene.wg_event(scene.writer, kind, task=scene.new_task(), **extra)
    assert scene.post(scene.writer, own).status_code == 200


def test_task_reads_take_only_events_of_the_task_workgroup(scene: Scene) -> None:
    """The reads of a task's `prompt`, `task.meta` and `task.agent_name` events take only the events stored in the
    task's workgroup, so a row stored before check 7 in another workgroup's scope counts for no task."""
    task = scene.new_task()
    events = [scene.wg_event(scene.writer, kind, task=task) for kind in ("prompt", "task.meta", "task.agent_name")]
    assert scene.post(scene.writer, *events).status_code == 200
    writer = uuid.UUID(scene.writer.id)
    # the places of the `task.meta` and `task.agent_name` reads among the hub's task columns
    title_at, name_at = TASK_FIELDS.index("title_event_id"), TASK_FIELDS.index("name_event_id")

    def reads() -> tuple[object, ...]:
        hub_row = scene.rows(f"SELECT {TASK_COLUMNS} FROM hub.task t WHERE t.id = %s", task)[0]
        device_row = scene.rows(f"SELECT {DEVICE_TASK_COLUMNS} FROM hub.task t WHERE t.id = %s", task)[0]
        with scene.world.hub.pool.connection() as connection:
            prompts = [prompt.event_id for prompt in task_prompts(connection, [task])[task]]
            created = _created_by(connection, uuid.UUID(task), writer)
        return (
            prompts,
            str(hub_row[title_at]) if hub_row[title_at] else None,
            str(hub_row[name_at]) if hub_row[name_at] else None,
            str(device_row[11]) if device_row[11] else None,
            str(device_row[13]) if device_row[13] else None,
            scene.rows(PROMPT_OF_PERSON, task, scene.writer.id, scene.writer.id),
            created,
        )

    prompt, meta, name = (event["header"]["id"] for event in events)
    assert reads() == ([prompt], meta, name, meta, name, [(1,)], True)
    # the same rows as a stored event of another workgroup's scope that names this task
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", (scene.draft.default_wg, task))
    assert reads() == ([], None, None, None, None, [], False)


def test_task_prompt_times_take_only_prompts_of_the_task_workgroup(scene: Scene) -> None:
    """The newest prompt that the attention inputs, the completion checks and the waiting notice read is a prompt of
    the task's workgroup: a prompt row stored in another workgroup's scope sets no prompt time and waits for no
    device."""
    task, session = scene.start_session()
    prompt = scene.prompt(scene.writer, task)
    assert scene.post(scene.writer, prompt).status_code == 200
    before = scene.world.hub.clock() - timedelta(minutes=1)
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        for kind in (COMPLETE_TYPE, "human.question"):
            connection.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " created_at, decided_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, 'succeeded',"
                " %s, %s FROM hub.session WHERE id = %s",
                (new_id(), kind, before, before, session),
            )
        connection.execute("UPDATE hub.task SET state = %s WHERE id = %s", (IDLE, task))

    def reads() -> tuple[object, ...]:
        now = scene.world.hub.clock()
        with scene.world.hub.pool.connection() as connection, connection.transaction():
            inputs = connection.execute(
                attention_store._INPUTS.format(person=attention_store.person_input("t.id")),
                {"task": task, "running": list(RUNNING_OPERATION_STATES), "now": now},
            ).fetchone()
            assert inputs is not None
            return (
                inputs[11] is not None,
                completion._reported(connection, uuid.UUID(task)) is not None,
                completion._asked(connection, uuid.UUID(task)),
                uuid.UUID(task) in completion.pending_reports(connection),
                len(waiting_rule(connection, [prompt["header"]["id"]], now)),
            )

    # the same rows as a stored prompt of another workgroup's scope that names this task
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", (scene.draft.default_wg, task))
    assert reads() == (False, True, True, True, 0)
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", (scene.wg, task))
    assert reads() == (True, False, False, False, 1)


def test_e4_signature(scene: Scene) -> None:
    event = scene.org_event(scene.admin)
    ct = bytearray(b64u_decode(event["ct"]))
    ct[0] ^= 1
    event["ct"] = b64u_encode(bytes(ct))
    assert _error(scene.post(scene.admin, event)) == (401, {"error": "signature_invalid"})
    forged = scene.org_event(scene.admin)
    forged["sig"] = scene.org_event(scene.admin)["sig"]
    assert _error(scene.post(scene.admin, forged))[1] == {"error": "signature_invalid"}


def test_e5_right_at_lh(scene: Scene) -> None:
    reader_prompt = scene.prompt(scene.reader, new_id())
    assert _error(scene.post(scene.reader, reader_prompt)) == (400, {"error": "author_not_writer"})
    member_profile = scene.org_event(scene.writer)
    assert _error(scene.post(scene.writer, member_profile)) == (400, {"error": "author_not_writer"})
    before_grant = scene.prompt(scene.writer, new_id(), lh=4)  # the writer joined, the workgroup does not exist yet
    assert _error(scene.post(scene.writer, before_grant)) == (400, {"error": "author_not_writer"})


def test_e5_right_at_receipt(scene: Scene) -> None:
    prompt = scene.prompt(scene.writer, new_id())
    scene.draft.add("grant", scene.admin, subject=scene.writer.id, wg=scene.wg, access="read")
    assert scene.draft.post(scene.admin).status_code == 200
    assert _error(scene.post(scene.writer, prompt)) == (400, {"error": "author_not_writer"})


def test_e5_archived_workgroup(scene: Scene) -> None:
    scene.draft.add("wg_archive", scene.admin, wg=scene.wg)
    assert scene.draft.post(scene.admin).status_code == 200
    assert _error(scene.post(scene.writer, scene.wg_event(scene.writer))) == (400, {"error": "author_not_writer"})


def test_e5_removed_author(scene: Scene) -> None:
    draft, admin = scene.draft, scene.admin
    event = scene.org_event(scene.stranger)
    assert _error(scene.post(scene.stranger, event)) == (400, {"error": "author_not_writer"})
    profile = scene.org_event(scene.reader, "member.profile", ref=scene.reader.id)
    draft.add("remove", admin, subject=scene.reader.id)
    draft.add("rotate", admin, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", admin, scope="wg", scope_id=draft.default_wg, epoch=2)
    draft.add("rotate", admin, scope="wg", scope_id=scene.wg, epoch=2)
    others = [admin, scene.writer]
    devices = [scene.device, scene.other_device]
    wraps = (
        draft.wraps(admin, "org", draft.id, 2, others + devices)
        + draft.wraps(admin, "wg", draft.default_wg, 2, others)
        + draft.wraps(admin, "wg", scene.wg, 2, others + devices)
    )
    assert draft.post(admin, wraps).status_code == 200
    # within the grace period, with the previous epoch: a removed author is never covered
    assert _error(scene.post(scene.reader, profile)) == (400, {"error": "author_not_writer"})


def test_e6_grace_period_boundaries(scene: Scene) -> None:
    clock = scene.world.hub.clock
    old = [scene.wg_event(scene.writer) for _ in range(3)]
    _rotate_wg(scene)
    assert _error(scene.post(scene.writer, scene.wg_event(scene.writer, epoch=3))) == (400, {"error": "epoch_stale"})
    assert scene.post(scene.writer, scene.wg_event(scene.writer, epoch=2)).status_code == 200
    clock.advance(599.999)
    assert scene.post(scene.writer, old[0]).status_code == 200
    clock.advance(0.001)  # exactly 600 s after the rotation
    assert scene.post(scene.writer, old[1]).status_code == 200
    clock.advance(0.001)
    assert _error(scene.post(scene.writer, old[2])) == (400, {"error": "epoch_stale"})
    assert scene.post(scene.writer, scene.wg_event(scene.writer, epoch=2)).status_code == 200


def test_e6_without_a_rotation_only_the_current_epoch(scene: Scene) -> None:
    assert _error(scene.post(scene.writer, scene.wg_event(scene.writer, epoch=2))) == (400, {"error": "epoch_stale"})


def test_e6_grace_needs_the_new_epoch_entitlement(scene: Scene) -> None:
    old = scene.wg_event(scene.writer)
    draft, admin = scene.draft, scene.admin
    draft.add("grant", admin, subject=scene.writer.id, wg=scene.wg, access="read")
    draft.add("grant", admin, subject=scene.writer.id, wg=scene.wg, access="write")
    assert draft.post(admin).status_code == 200
    assert scene.post(scene.writer, old).status_code == 200  # rights at lh and at receipt, current epoch


def test_e7_session_runs_on_the_author_device(scene: Scene) -> None:
    _task, session = scene.start_session()
    assert len(scene.append(scene.device, scene.session_event(scene.device, session))) == 1
    with pytest.raises(HubError) as other:
        scene.append(scene.other_device, scene.session_event(scene.other_device, session))
    assert other.value.code == "author_not_writer"
    with pytest.raises(HubError) as unknown:
        scene.append(scene.device, scene.session_event(scene.device, new_id()))
    assert unknown.value.code == "author_not_writer"
    _task, unplaced = scene.start_session(placed=False)
    with pytest.raises(HubError) as nowhere:
        scene.append(scene.device, scene.session_event(scene.device, unplaced))
    assert nowhere.value.code == "author_not_writer"
    wrong_task = scene.wg_event(scene.device, "session.status", task=new_id(), session=session)
    with pytest.raises(HubError) as mismatch:
        scene.append(scene.device, wrong_task)
    assert mismatch.value.code == "author_not_writer"
    params = scene.wg_event(scene.device, "operation.params", ref=new_id())
    assert scene.append(scene.device, params)[0].scope_seq == 2  # no session kind: no E7


@pytest.mark.parametrize("kind", ["session.error", "workvm.run", "workvm.state"])
def test_e7_knows_every_session_kind_of_the_matrix(scene: Scene, kind: str) -> None:
    """KOR-40: the store takes its session kinds from the matrix, so a kind added there (`session.error`, the work-VM
    kinds) finds the session's device instead of failing E7."""
    assert kind in SESSION_KINDS
    _task, session = scene.start_session()
    assert len(scene.append(scene.device, scene.session_event(scene.device, session, kind))) == 1


def _oversized(event: Json, size: int, author: Any) -> Json:
    """The event with a random `ct` of `size` bytes, correctly signed (the hub never decrypts)."""
    ct = secrets.token_bytes(size)
    sig = author.sign(signed.signature_text(event_format.FORMAT, event["header"], ct))
    return {"header": event["header"], "ct": b64u_encode(ct), "sig": b64u_encode(sig)}


def test_e8_sizes(scene: Scene) -> None:
    _task, session = scene.start_session()
    task = scene.sessions[session][0]
    output = scene.session_event(scene.device, session, "session.output")
    with pytest.raises(HubError) as too_big:
        scene.append(scene.device, _oversized(output, 256 * 1024 + 1, scene.device.identity.sig))
    assert too_big.value.code == "size_exceeded"
    fits = scene.session_event(scene.device, session, "session.output")
    assert scene.append(scene.device, _oversized(fits, 256 * 1024, scene.device.identity.sig))[0].task_id == task
    large = scene.wg_event(scene.writer)
    over = _oversized(large, 256 * 1024 + 1, scene.writer.identity.sig)
    assert _error(scene.post(scene.writer, over, extensions={"contract": False})) == (400, {"error": "size_exceeded"})
    limit = _oversized(scene.wg_event(scene.writer), 256 * 1024, scene.writer.identity.sig)
    assert scene.post(scene.writer, limit).status_code == 200


# --- E9, batches ----------------------------------------------------------------------------------------------


def test_e9_replay_and_conflict(scene: Scene, emitted: list[Any]) -> None:
    clock = scene.world.hub.clock
    event = scene.wg_event(scene.writer)
    first = scene.post(scene.writer, event).json()["results"][0]
    _rotate_wg(scene)
    clock.advance(3600)  # far beyond the grace period: a replay is not checked again
    again = scene.post(scene.writer, event)
    assert again.json() == {"results": [{**first, "replayed": True}]}
    assert scene.rows(
        "SELECT count(*) FROM hub.audit WHERE action = 'event.append' AND event_id = %s", event["header"]["id"]
    ) == [(1,)]
    assert len(emitted) == 1
    changed = copy.deepcopy(event)
    changed["header"]["ts"] = format_time(clock())
    assert _error(scene.post(scene.writer, changed, extensions={"contract": False})) == (
        409,
        {"error": "event_conflict"},
    )
    other = scene.wg_event(scene.writer, epoch=2)
    other["header"]["id"] = event["header"]["id"]
    assert _error(scene.post(scene.writer, other))[1] == {"error": "event_conflict"}


def test_e9_inside_one_batch(scene: Scene) -> None:
    event = scene.wg_event(scene.writer)
    response = scene.post(scene.writer, event, event)
    assert [item["replayed"] for item in response.json()["results"]] == [False, True]
    assert {item["scope_seq"] for item in response.json()["results"]} == {1}
    changed = scene.wg_event(scene.writer)
    twin = copy.deepcopy(changed)
    twin["header"]["ref"] = ""
    twin["sig"] = scene.wg_event(scene.writer)["sig"]
    assert _error(scene.post(scene.writer, changed, twin))[1] == {"error": "event_conflict"}


def test_a_batch_is_all_or_nothing(scene: Scene, published: MemoryPublisher, emitted: list[Any]) -> None:
    good = [scene.wg_event(scene.writer), scene.org_event(scene.writer, "member.profile", ref=scene.writer.id)]
    bad = scene.prompt(scene.reader, new_id())
    response = scene.post(scene.writer, *good, scene.wg_event(scene.writer, epoch=2))
    assert _error(response) == (400, {"error": "epoch_stale"})
    assert scene.rows("SELECT count(*) FROM hub.event WHERE author_id = %s", scene.writer.id) == [(0,)]
    assert scene.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", scene.wg) == []
    assert (published.items(), emitted) == ([], [])
    assert _error(scene.post(scene.reader, bad))[1] == {"error": "author_not_writer"}
    ok = scene.post(scene.writer, *good)
    assert [item["scope_seq"] for item in ok.json()["results"]] == [1, 4]


def test_request_limits(scene: Scene) -> None:
    events = [{"event": scene.wg_event(scene.writer)} for _ in range(101)]
    response = scene.writer.browser.post("/v1/events", json={"events": events}, extensions={"contract": False})
    assert _error(response)[1]["error"] == "request_invalid"
    empty = scene.writer.browser.post("/v1/events", json={"events": []}, extensions={"contract": False})
    assert _error(empty)[1]["error"] == "request_invalid"
    unknown = scene.writer.browser.post(
        "/v1/events", json={"events": [{"event": scene.wg_event(scene.writer), "x": 1}]}, extensions={"contract": False}
    )
    assert _error(unknown)[1]["error"] == "request_invalid"
    stringly = scene.writer.browser.post(
        "/v1/events",
        json={"events": [{"event": scene.wg_event(scene.writer), "notify": "true"}]},
        extensions={"contract": False},
    )
    assert _error(stringly)[1]["error"] == "request_invalid"
    full = scene.writer.browser.post("/v1/events", json={"events": events[:100]})
    assert [item["scope_seq"] for item in full.json()["results"]] == list(range(1, 101))


def test_a_log_batch_carries_events_of_its_own_org_only(scene: Scene) -> None:
    other = scene.world.public_org(scene.admin)
    foreign = other.event(scene.admin, "org.profile", lh=0)
    scene.draft.add("grant", scene.admin, subject=scene.reader.id, wg=scene.wg, access="write")
    response = scene.draft.post(scene.admin, events=[foreign])
    assert _error(response) == (400, {"error": "header_invalid"})
    own = scene.org_event(scene.admin, lh=scene.lh)
    assert scene.draft.post(scene.admin, events=[own]).status_code == 200


def test_org_routes_announce_their_events(world: Any, published: MemoryPublisher, emitted: list[Any]) -> None:
    draft = world.public_org()
    assert [ids["kind"] for _name, ids in emitted] == ["org.profile", "wg.profile", "member.profile"]
    assert [item.frame for item in published.items()].count("event") == 3
    assert {str(ids["org_id"]) for _name, ids in emitted} == {draft.id}


def test_a_failing_fan_out_never_fails_the_committed_request(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("fan-out down")

    monkeypatch.setattr("agent_hub.events.notify.publish", broken)
    event = scene.wg_event(scene.writer)
    assert scene.post(scene.writer, event).status_code == 200
    assert "announcing event" in caplog.text
    assert scene.rows("SELECT count(*) FROM hub.event WHERE id = %s", event["header"]["id"]) == [(1,)]
