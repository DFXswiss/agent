"""U-RUN-final-archive (ADR-5806 step 4): the end of a subagent makes its final archive due; it is exported, sealed and
sent like a checkpoint, kept per conversation, reported to the hub (`session.archive`), and its guest is released
afterwards (`contexts.final_archive`, `Checkpointer`, `store`, `session_state`, `taskwipe.wipe.GATES`).

Before this step a subagent's request was dropped as `session_gone` and its conversation left the device with the
guest's cleanup. Old and new side by side: a hub before `contexts.api` 5 and a guest without
`SUBAGENT-FINAL-ARCHIVE`.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from agent_runner.contexts import final_archive, session_request, store
from agent_runner.contexts.checkpoint import MAX_ATTEMPTS, Checkpointer
from agent_runner.crypto import context as crypto
from agent_runner.guestlink.client import CONTROL_ACTIONS
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.sessions import records
from agent_runner.subagents import guest_features
from agent_runner.taskwipe import wipe

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import EXCLUDING, TASK
from .kit import CKit, archive, bulky, ckit
from .test_checkpoint import AT, due_now, due_rows, expire_after_first_chunk, guest_changes, objects, observe

ACTION = "session.archive"


def archiving(ck: CKit, api: int = final_archive.ARCHIVE_API) -> None:
    """The hub of the kit takes the archive of a subagent (`contexts.api`)."""
    senv = ck.pk.kit.session_env
    senv.desired = {**(senv.desired or {}), "contexts": {"api": api, **EXCLUDING}}


async def child_of(env: Any, *, api: int = final_archive.ARCHIVE_API) -> tuple[CKit, str]:
    """The kit with one subagent whose guest exports a conversation; `api`: the hub's `contexts.api`."""
    ck = await ckit(env)
    archiving(ck, api)
    sid = await ck.pk.add_session(2, state="working", depth=1)
    ck.guest.archives[sid] = archive(session_id=sid)
    return ck, sid


async def details(ck: CKit) -> list[dict[str, Any]]:
    return [item["detail"] for item in await ck.audits(ACTION)]


def controls(ck: CKit) -> list[Any]:
    return [value for name, value in ck.guest.calls if name == "control"]


def exports(ck: CKit) -> list[str]:
    return [value[0] for name, value in ck.guest.calls if name == "export_context"]


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, None),
        ({}, None),
        ({"contexts": {}}, None),
        ({"contexts": {"api": True}}, None),
        ({"contexts": {"api": "5"}}, None),
        ({"contexts": {"api": 4}}, False),
        ({"contexts": {"api": 5}}, True),
        ({"contexts": {"api": 6}}, True),
    ],
)
def test_only_an_answer_of_the_hub_says_whether_it_takes_the_archive(desired: Any, expected: bool | None) -> None:
    """A missing answer is None, never the "no" that lets the guest delete the only copy (E-76)."""
    assert final_archive.takes(desired) is expected


def test_a_reason_is_the_words_of_the_log_line_and_never_longer_than_its_bound() -> None:
    assert final_archive.reason_of("export_refused error=state_conflict cause=unknown") == (
        "export_refused:error=state_conflict:cause=unknown"
    )
    assert final_archive.reason_of("vm_gone") == "vm_gone"
    assert final_archive.reason_of(" \n") == "unknown"
    long = final_archive.reason_of("word " * 100)
    assert len(long) <= final_archive.REASON_MAX
    assert not long.endswith(":")
    assert final_archive.RELEASE in CONTROL_ACTIONS


@pytest.mark.parametrize(
    ("why", "reason"),
    [
        ("  a/b\tc\n", "path:c"),
        ("export_failed error=/home/someone/notes.txt attempts=8", "export_failed:path:attempts=8"),
        ("export_failed C:\\Users\\someone", "export_failed:path"),
        ("export_failed ~someone", "export_failed:path"),
        ("/ /", "path:path"),
    ],
)
def test_no_part_of_a_path_gets_into_a_reason(why: str, reason: str) -> None:
    assert final_archive.reason_of(why) == reason


@pytest.mark.parametrize("placed", [True, False])
def test_a_started_runner_waits_for_the_hubs_answer_and_releases_nothing(rig: Rig, placed: bool) -> None:
    """The time between the start of the runner and its first reconcile: whether the hub takes the archive is not
    known, so the guest keeps the only copy, no attempt is used up and nothing is reported on a guess."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        if not placed:
            async with env.pool.connection() as conn:
                await conn.execute("UPDATE runner.session SET vm_id = NULL WHERE id = %s", (sid,))
        senv = ck.pk.kit.session_env
        senv.desired = None
        worker = Checkpointer(ck.contexts)
        due = await due_now(ck, sid)
        for _ in range(MAX_ATTEMPTS + 1):
            assert await worker.take(due, last=True) == "postponed"
        assert (exports(ck), controls(ck), await details(ck), await objects(ck)) == ([], [], [], [])
        assert any("decision_missing cause=contexts.api" in line for line in ck.lines)
        later = senv.wall() + 10
        senv.wall = lambda: later
        [waiting] = await due_rows(ck)
        assert waiting.attempts == 0
        senv.desired = {"contexts": {**EXCLUDING}}  # an answer without the value is none either
        assert await worker.take(waiting, last=True) == "postponed"
        archiving(ck)
        assert await worker.take(waiting, last=True) == ("taken" if placed else "dropped")
        [detail] = await details(ck)
        if placed:
            assert detail["state"] == "taken"
            assert controls(ck) == [(sid, "release")]
        else:
            assert detail == {"state": "none", "reason": "never_started"}

    run(rig, body)


def test_the_end_of_a_subagent_makes_its_archive_due_and_nothing_else_does(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await observe(ck, sid, state="idle", at=AT)
        assert await due_rows(ck) == []  # no checkpoint at the end of a turn
        ck.contexts.wake.clear()
        await observe(ck, sid, state="stopped", at=AT)
        assert [row.session_id for row in await due_rows(ck)] == [sid]
        assert ck.contexts.wake.is_set()
        other = await ck.pk.add_session(3, state="working", depth=2)
        await observe(ck, other, state="failed", at=AT)
        assert sorted(row.session_id for row in await due_rows(ck)) == sorted([sid, other])
        async with env.pool.connection() as conn:  # the marks of a main session's rest stay with main sessions
            cur = await conn.execute("SELECT count(*) FROM runner.context_session WHERE turn_ended")
            assert await cur.fetchone() == (0,)
            assert await store.mark_periodic(conn, interval_s=0.0, at=ck.contexts.now()) == 0

    run(rig, body)


def test_an_end_no_guest_reported_is_archived_or_its_reason_recorded(rig: Rig) -> None:
    """A stop the runner settled alone, a start that reached no VM, a VM that is gone: the next round finds each."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        unplaced = await ck.pk.add_session(3, state="working", depth=1)
        before = await ck.pk.add_session(4, state="working", depth=1)
        main = await ck.pk.add_session(5, state="idle")
        now = ck.contexts.now()
        async with env.pool.connection() as conn:
            ended = "UPDATE runner.session SET state = 'stopped', ended_at = %s WHERE id = %s"
            for at, session in ((now, sid), (now - store.ENDED_WITHIN, before), (now, main)):
                await conn.execute(ended, (at, session))
            await conn.execute(
                "UPDATE runner.session SET state = 'failed', ended_at = %s, vm_id = NULL WHERE id = %s", (now, unplaced)
            )
        worker = Checkpointer(ck.contexts)
        assert await worker.round() == 2
        found = {item["session_id"]: item["detail"] for item in await ck.audits(ACTION)}
        assert sorted(found) == sorted([sid, unplaced])
        assert found[sid]["state"] == "taken"
        assert found[unplaced] == {"state": "none", "reason": "never_started"}
        assert await worker.round() == 0  # asked once, also when nothing was archived

    run(rig, body)


def test_a_main_sessions_checkpoint_is_exported_before_waiting_archives(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await observe(ck, sid, state="stopped", at=AT)
        main = await ck.pk.add_session(5, state="idle")
        later = ck.pk.kit.session_env.wall() + 10
        ck.pk.kit.session_env.wall = lambda: later
        await observe(ck, main, state="idle", at=AT)
        async with env.pool.connection() as conn:
            assert [row.session_id for row in await store.due(conn, ck.contexts.now())] == [main, sid]
            assert [row.session_id for row in await store.due(conn, ck.contexts.now(), 1)] == [main]

    run(rig, body)


def test_the_archive_of_an_ended_subagent_is_sealed_reported_sent_and_leaves_the_cache(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await observe(ck, sid, state="stopped", at=AT)
        [due] = await due_rows(ck)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(due) == "taken"
        [obj] = await objects(ck)
        assert (obj.child, obj.state, obj.session_id, obj.task_id) == (True, "sealed", sid, TASK)
        assert obj.manifest["session"] == sid  # the key of the archive is the subagent's own session
        assert await details(ck) == [{"state": "taken", "unsaved": 0, "object_id": obj.object_id}]
        assert controls(ck) == []  # a guest without the change is not told: it removes the subagent by its own times
        assert await worker.upload_round() == 1
        assert ck.store.committed[obj.object_id]["manifest"]["session"] == sid
        assert await objects(ck) == []  # the hub holds it, and nothing continues from it on this device
        assert ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, 0) is None
        assert len(await details(ck)) == 1  # the hub marks it complete itself when it commits
        assert await due_rows(ck) == []

    run(rig, body)


def test_the_files_git_does_not_hold_are_counted_in_the_report(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        ck.guest.archives[sid] = archive(session_id=sid, work={"notes.txt": b"unsaved", "b.txt": b"unsaved too"})
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
        [detail] = await details(ck)
        assert (detail["state"], detail["unsaved"]) == ("taken", 2)

    run(rig, body)


def test_a_guest_with_the_change_is_released_once_the_archive_is_sealed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert controls(ck) == [(sid, "release")]
        assert any(f"archive_released session_id={sid}" in line for line in ck.lines)
        # the same conversation asked again: nothing new is sealed or reported, the guest is told again
        assert await worker.take(await due_now(ck, sid)) == "identical"
        assert controls(ck) == [(sid, "release")] * 2
        assert len(await details(ck)) == 1
        # a release that does not arrive never fails the take: the guest then removes the subagent by its own times
        outcomes = [
            (GuestUnreachable("control"), "archive_release_failed", "code=guest_unreachable"),
            (GuestRefused("control", 409, "state_conflict"), "archive_release_refused", "error=state_conflict"),
            (ValueError("broken"), "archive_release_failed", "error=ValueError"),
        ]
        for number, (failure, line, why) in enumerate(outcomes):
            ck.guest.fail["control"] = failure
            ck.guest.archives[sid] = archive(session_id=sid, work={"notes.txt": str(number).encode()})
            assert await worker.take(await due_now(ck, sid)) == "taken"
            assert any(line in text and why in text for text in ck.lines)

    run(rig, body)


@pytest.mark.parametrize("gone", ["refused", "damaged", "committed"])
def test_an_unchanged_export_is_sealed_again_when_no_whole_copy_is_left(rig: Rig, gone: str) -> None:
    """The guest is released after an unchanged export only while the archive sealed before still exists."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        [old] = await objects(ck)
        if gone == "refused":  # a chunk is missing: the upload ends refused, and only the guest still has the session
            ck.contexts.cache.remove(old.object_id)
            assert await worker.upload_round() == 1
            [refused] = await objects(ck)
            assert refused.state == "refused"
        elif gone == "damaged":
            ck.contexts.cache.write_chunk(old.task_id, old.object_id, 0, b"not the sealed chunk")
        else:  # the hub holds it and the cache let its row go: sealing once more costs an upload, never a copy
            assert await worker.upload_round() == 1
            assert await objects(ck) == []
        later = ck.pk.kit.session_env.wall() + 10
        ck.pk.kit.session_env.wall = lambda: later
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert any(f"archive_sealed_again session_id={sid}" in line for line in ck.lines)
        [new] = [row for row in await objects(ck) if row.object_id != old.object_id]
        assert (new.state, new.child) == ("sealed", True)
        assert ck.contexts.cache.read_chunk(new.task_id, new.object_id, 0) is not None
        assert (await details(ck))[-1]["object_id"] == new.object_id
        assert controls(ck) == [(sid, "release")] * 2  # told only after each seal
        # with the new copy whole the same content is not sealed a third time
        assert await worker.take(await due_now(ck, sid)) == "identical"

    run(rig, body)


def test_a_main_session_is_never_released_or_reported(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        archiving(ck)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        sid = await ck.pk.add_session(state="idle")
        ck.guest.archives[sid] = archive()
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        ck.guest.fail["export_context"] = GuestRefused("context_export", 409, "forbidden")
        assert await worker.take(await due_now(ck, sid)) == "dropped"
        [obj] = await objects(ck)
        assert obj.child is False
        assert controls(ck) == []
        assert await details(ck) == []

    run(rig, body)


def test_a_hub_that_takes_no_archive_gets_none_and_the_subagent_is_released(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env, api=final_archive.ARCHIVE_API - 1)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        await observe(ck, sid, state="stopped", at=AT)
        [due] = await due_rows(ck)
        assert await Checkpointer(ck.contexts).take(due) == "dropped"
        assert exports(ck) == []  # nothing is exported that nobody takes
        assert await objects(ck) == []
        assert await details(ck) == []  # such a hub knows no `session.archive`
        assert controls(ck) == [(sid, "release")]
        line = f"checkpoint_dropped session_id={sid} {final_archive.HUB_WITHOUT} outcome=dropped"
        assert any(line in text for text in ck.lines)

    run(rig, body)


def test_a_subagent_without_a_conversation_is_reported_with_its_reason_and_released(rig: Rig) -> None:
    """An agent program whose conversation the guest cannot export answers `state_conflict`: a recorded reason, never a
    silent skip."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 409, "state_conflict")
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "dropped"
        reason = "export_refused:error=state_conflict:cause=unknown"
        assert await details(ck) == [{"state": "none", "reason": reason}]
        assert controls(ck) == [(sid, "release")]
        assert await objects(ck) == []

    run(rig, body)


@pytest.mark.parametrize("error", ["size_exceeded", "forbidden", "not_found"])
def test_a_refused_export_is_reported_and_the_guest_keeps_the_only_copy(rig: Rig, error: str) -> None:
    """Above the export limit of the transcript, or another refusal: no archive, the reason at the hub, and no release -
    the guest keeps the subagent by the rule of a main session (its retention)."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        ck.guest.fail["export_context"] = GuestRefused("context_export", 413, error)
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "dropped"
        assert await details(ck) == [{"state": "none", "reason": f"export_refused:error={error}:cause=unknown"}]
        assert controls(ck) == []

    run(rig, body)


def test_attempts_that_run_out_are_reported_and_do_not_release(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        worker = Checkpointer(ck.contexts)
        ck.guest.fail["export_context"] = GuestUnreachable("context_export")
        assert await worker.take(await due_now(ck, sid)) == "postponed"
        assert await details(ck) == []
        async with env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET next_at = NULL, attempts = %s", (MAX_ATTEMPTS - 1,))
        [due] = await due_rows(ck)
        assert await worker.take(due) == "dropped"
        [detail] = await details(ck)
        assert detail["state"] == "none"
        assert detail["reason"].startswith("export_failed:error=")
        assert detail["reason"].endswith(f":attempts={MAX_ATTEMPTS}")
        assert controls(ck) == []

    run(rig, body)


def test_without_the_key_of_the_workgroup_nothing_is_exported(rig: Rig) -> None:
    """The guest counts an export it handed out as the session's final state: the key is asked before the export."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "postponed"
        assert exports(ck) == []
        assert any("key_missing" in line for line in ck.lines)
        assert await details(ck) == []

    run(rig, body)


def test_an_archive_the_hub_refuses_stays_in_the_cache_and_is_reported(rig: Rig) -> None:
    """The hub's limit of one archive (32 MiB by default) or its quota: the sealed copy is the only one and stays."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        ck.store.refuse["put"] = (413, "quota_exceeded")
        ck.store.refuse_detail["put"] = {"quota": {"scope": "object", "limit": 1, "used": 0}}
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        assert await worker.upload_round() == 1
        [obj] = await objects(ck)
        assert (obj.state, obj.child) == ("refused", True)
        assert ck.contexts.cache.read_chunk(obj.task_id, obj.object_id, 0) is not None
        taken, refused = await details(ck)
        assert taken["state"] == "taken"
        reason = "upload_refused:code=quota_exceeded"
        assert refused == {"state": "refused", "reason": reason, "object_id": obj.object_id}
        ck.contexts.cache_bytes = 0
        assert await worker.evict() == []  # never removed for room
        # it holds the wipe of its task, also when a main session's newer checkpoint is committed
        ck.store.refuse.clear()
        main = await ck.pk.add_session(5, state="idle")
        ck.guest.archives[main] = archive(session_id=main)
        later = ck.pk.kit.session_env.wall() + 10
        ck.pk.kit.session_env.wall = lambda: later
        assert await worker.take(await due_now(ck, main)) == "taken"
        assert await worker.upload_round() == 1
        assert sorted((row.child, row.state) for row in await objects(ck)) == [(False, "committed"), (True, "refused")]
        async with env.pool.connection() as conn:
            cur = await conn.execute(dict(wipe.GATES)["upload"], {"task": TASK})
            assert await cur.fetchone() is not None
            # a newer committed archive of the same subagent stands for it (before the cache lets both go)
            await conn.execute(
                "UPDATE runner.context_object SET child = true, session_id = %s WHERE state = 'committed'", (sid,)
            )
            cur = await conn.execute(dict(wipe.GATES)["upload"], {"task": TASK})
            assert await cur.fetchone() is None
        assert len(await worker.evict()) == 2
        assert await objects(ck) == []

    run(rig, body)


def test_the_archive_of_a_subagent_is_no_checkpoint_of_its_task_and_waits_behind_them(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        ck.store.refuse["put"] = (503, "unavailable")
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        second = await ck.pk.add_session(3, state="working", depth=1)
        ck.guest.archives[second] = archive(session_id=second)
        main = await ck.pk.add_session(5, state="idle")
        ck.guest.archives[main] = archive(session_id=main)
        later = ck.pk.kit.session_env.wall() + 10
        ck.pk.kit.session_env.wall = lambda: later
        assert await worker.take(await due_now(ck, second)) == "taken"
        assert await worker.take(await due_now(ck, main)) == "taken"
        async with env.pool.connection() as conn:
            assert [row.session_id for row in await store.objects_of_task(conn, TASK)] == [main]
            waiting = await store.uploads(conn, ck.contexts.now())
        assert [(row.session_id, row.child) for row in waiting] == [(main, False), (sid, True), (second, True)]
        # the sealed archive of each subagent is kept while the hub does not hold it, whatever the cache's size
        ck.contexts.cache_bytes = 0
        assert await worker.evict() == []
        assert len(await objects(ck)) == 3

    run(rig, body)


def test_a_checkpoint_sealed_during_a_round_goes_before_the_archives_still_waiting(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, first = await child_of(env)
        worker = Checkpointer(ck.contexts)
        second = await ck.pk.add_session(3, state="working", depth=1)
        ck.guest.archives[second] = archive(session_id=second)
        main = await ck.pk.add_session(5, state="idle")
        ck.guest.archives[main] = archive(session_id=main)
        for sid in (first, second):
            assert await worker.take(await due_now(ck, sid)) == "taken"
        sent: list[str] = []
        send = worker.upload

        async def upload(obj: store.StoredObject) -> str:
            sent.append(obj.session_id)
            result = await send(obj)
            if len(sent) == 1:  # the turn of the main session ends while the first archive is sent
                assert await worker.take(await due_now(ck, main)) == "taken"
            return result

        worker.upload = upload  # type: ignore[method-assign]
        assert await worker.upload_round() == 3
        assert sent[1] == main
        assert sorted(sent) == sorted([first, main, second])

    run(rig, body)


def test_an_expired_upload_of_a_subagent_goes_up_again_from_the_cache(rig: Rig) -> None:
    """The guest let the subagent go when its archive was sealed: no new export exists, so the cached archive is sealed
    again as a new object and no request becomes due."""

    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        noise = random.Random(7).randbytes(3 * crypto.CHUNK_BYTES)
        ck.guest.archives[sid] = bulky(noise, session_id=sid)
        expire_after_first_chunk(ck)
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        [old] = await objects(ck)
        exported = len(exports(ck))
        assert await worker.upload_round() == 1
        assert any("upload_expired" in line for line in ck.lines)
        assert await due_rows(ck) == []
        [new] = await objects(ck)  # the expired copy went with the one sealed again from it
        assert (new.state, new.child) == ("sealed", True)
        assert new.object_id != old.object_id
        assert new.manifest["ts"] == old.manifest["ts"]
        vars(ck.store).pop("route", None)
        assert await worker.upload_round() == 1
        assert new.object_id in ck.store.committed
        assert await objects(ck) == []  # the committed one went, and the refused older copy with it
        assert len(exports(ck)) == exported
        assert [detail["state"] for detail in await details(ck)] == ["taken"]

    run(rig, body)


def test_an_expired_upload_whose_cached_archive_is_gone_is_reported_refused(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        ck.store.refuse["commit"] = (404, "not_found")
        worker = Checkpointer(ck.contexts)
        assert await worker.take(await due_now(ck, sid)) == "taken"
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.scope_key WHERE scope = 'wg'")
        assert await worker.upload_round() == 1
        [obj] = await objects(ck)
        assert obj.state == "refused"
        assert await due_rows(ck) == []
        assert (await details(ck))[-1] == {
            "state": "refused",
            "reason": "upload_expired:code=not_found",
            "object_id": obj.object_id,
        }

    run(rig, body)


def test_the_start_of_a_subagent_orders_the_final_archive_on_a_guest_that_knows_it(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck, sid = await child_of(env)
        main = await ck.pk.add_session(5, state="idle")
        async with env.pool.connection() as conn:
            child, parent = await records.get(conn, sid), await records.get(conn, main)
        assert child is not None
        assert parent is not None
        older: dict[str, Any] = {}
        await final_archive.order(env.context, child, older)
        assert older == {}  # an older guest refuses the unknown field
        await guest_changes(ck, guest_features.FINAL_ARCHIVE.name)
        request: dict[str, Any] = {}
        await final_archive.order(env.context, child, request)
        assert request == {final_archive.FIELD: True}
        untouched: dict[str, Any] = {}
        await final_archive.order(env.context, parent, untouched)
        assert untouched == {}  # a main session is kept until its export in any case
        ordered = {amender.name: amender for amender in session_request.AMENDERS}["contexts.final_archive"]
        assert ordered.amend is final_archive.order
        assert ordered.on_resume  # every start of the subagent names it

    run(rig, body)
