"""U-RUN-crypto (ADR-776 section 2a): the key of a task, made on its first seal, destroyed by its wipe."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import os
import re
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner import bulkio, identity, taskkeys
from agent_runner.central import handover
from agent_runner.central import operations as central_operations
from agent_runner.contexts import involvement
from agent_runner.crypto import storage
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import x25519_public_raw
from agent_runner.errors import RunnerError
from agent_runner.operations import records, results
from agent_runner.operations.pipeline import Pipeline
from agent_runner.taskkeys import KeyGone, TaskKeys

TASK = "01930004-0000-7000-8000-000000000001"
OTHER = "01930004-0000-7000-8000-000000000002"
CONTEXT = storage.operation_context("01930005-0000-7000-8000-000000000001", "result")


def test_a_task_key_seals_opens_and_is_destroyed(tmp_path: Path) -> None:
    keys = TaskKeys.for_home(tmp_path / "home")
    assert keys.key(TASK, create=False) is None
    with pytest.raises(KeyGone):
        keys.open(TASK, CONTEXT, b"x" * 40)
    blob = keys.seal(TASK, CONTEXT, b"a log line")
    path = keys.path(TASK)
    assert path == tmp_path / "home" / "keys" / "tasks" / f"{TASK}.key"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert keys.key(TASK, create=True) == path.read_bytes()  # kept, never made twice
    assert keys.open(TASK, CONTEXT, blob) == b"a log line"
    with pytest.raises(CryptoError):  # bound to its row
        keys.open(TASK, storage.operation_context("01930005-0000-7000-8000-000000000001", "answer"), blob)
    keys.seal(OTHER, CONTEXT, b"")
    with pytest.raises(CryptoError):  # another task's key
        keys.open(OTHER, CONTEXT, blob)
    assert keys.destroy(TASK) is True
    assert not path.exists()
    assert keys.destroy(TASK) is False
    with pytest.raises(KeyGone):
        keys.open(TASK, CONTEXT, blob)
    # a key made again (a reopened task) is another one: the old ciphertext stays closed
    keys.seal(TASK, CONTEXT, b"")
    with pytest.raises(CryptoError):
        keys.open(TASK, CONTEXT, blob)


def test_destroy_removes_the_name_then_overwrites_the_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The name goes first, then the open file's bytes are overwritten with zeros and synced; a reader that asks for
    the key meanwhile waits for the lock and finds none - it never caches a half-destroyed key."""
    keys = TaskKeys(tmp_path / "tasks")
    keys.seal(TASK, CONTEXT, b"")
    path = keys.path(TASK)
    written: list[tuple[bool, bytes]] = []
    readers: list[threading.Thread] = []
    found: list[bytes | None] = []
    pwrite = os.pwrite

    def watch(fd: int, data: bytes, offset: int) -> int:
        written.append((path.exists(), data))
        reader = threading.Thread(target=lambda: found.append(keys.key(TASK, create=False)))
        reader.start()  # a reader of the kept chat, in another pool thread
        readers.append(reader)
        return pwrite(fd, data, offset)

    monkeypatch.setattr(os, "pwrite", watch)
    assert keys.destroy(TASK)
    readers[0].join()
    assert written == [(False, bytes(taskkeys.KEY_BYTES))]  # removed before it was overwritten
    assert found == [None]
    assert keys.cached(TASK) is None
    # a file of zeros (a crash in an older `destroy`) is never taken for a key
    path.write_bytes(bytes(taskkeys.KEY_BYTES))
    with pytest.raises(RunnerError) as refused:
        keys.key(TASK, create=True)
    assert refused.value.code == "task_key_invalid"


def test_the_keys_of_a_missing_or_unreadable_directory(tmp_path: Path) -> None:
    """Only a missing directory holds no keys; an unreadable one raises, on every Python version."""
    keys = TaskKeys(tmp_path / "tasks")
    assert keys.tasks() == []
    keys.seal(TASK, CONTEXT, b"")
    (tmp_path / "tasks" / "notes.txt").write_text("x")
    (tmp_path / "tasks" / "bad.key").write_bytes(bytes(range(taskkeys.KEY_BYTES)))
    assert keys.tasks() == [TASK]
    (tmp_path / "tasks").chmod(0)
    try:
        if os.geteuid() != 0:  # root reads any directory
            with pytest.raises(PermissionError):
                keys.tasks()
    finally:
        (tmp_path / "tasks").chmod(0o700)


def test_two_writers_keep_the_first_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keys = TaskKeys(tmp_path / "tasks")
    first = bytes(range(taskkeys.KEY_BYTES))
    write = identity.write_new_file

    def racing(path: Path, data: bytes) -> None:
        write(path, first)  # another writer was first
        write(path, data)  # this one is refused `identity_exists`

    monkeypatch.setattr(taskkeys, "write_new_file", racing)
    assert keys.key(TASK, create=True) == first

    def broken(path: Path, data: bytes) -> None:
        raise RunnerError("identity_symlink", path.name)

    monkeypatch.setattr(taskkeys, "write_new_file", broken)
    with pytest.raises(RunnerError) as refused:
        keys.key(OTHER, create=True)
    assert refused.value.code == "identity_symlink"


def test_the_key_is_read_off_the_event_loop_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """`records.task_key` reads or makes the key in the bulk-file pool; a key the process holds needs no file work."""
    keys = taskkeys.current()
    calls: list[str] = []
    run = bulkio.run

    async def counted(work: Any, *args: Any, **keywords: Any) -> Any:
        calls.append(work.__name__)
        return await run(work, *args, **keywords)

    monkeypatch.setattr(bulkio, "run", counted)

    async def main() -> None:
        assert await records.task_key(TASK, create=False) is None
        made = await records.task_key(TASK)
        assert made == keys.path(TASK).read_bytes()
        assert await records.task_key(TASK) == made  # from memory
        keys.destroy(TASK)
        assert await records.task_key(TASK, create=False) is None

    asyncio.run(main())
    assert calls == ["key", "key", "key"]


def test_bad_names_keys_and_a_missing_installation(tmp_path: Path) -> None:
    keys = TaskKeys(tmp_path / "tasks")
    for bad in ("01930004-0000-7000-8000-00000000000G", "../x", "01930004-0000-7000-8000-00000000000A"):
        with pytest.raises(ValueError, match="lower-case UUID"):
            keys.path(bad)
    (tmp_path / "tasks").mkdir()
    keys.path(TASK).write_bytes(b"short")
    with pytest.raises(RunnerError) as refused:
        keys.key(TASK, create=True)
    assert refused.value.code == "task_key_invalid"
    taskkeys.install(None)
    with pytest.raises(RunnerError) as missing:
        taskkeys.current()
    assert missing.value.code == "task_keys_missing"


def test_a_result_keeps_only_its_references_in_plaintext() -> None:
    pull = {"number": 7, "url": "https://github.com/o/r/pull/7", "id": 9, "draft": True, "title": "secret"}
    assert records.references("github.create_pull_request", pull) == {
        "number": 7,
        "url": "https://github.com/o/r/pull/7",
        "id": 9,
        "draft": True,
    }
    found = {"head": {"ref": "fix", "sha": "a" * 40, "label": "o:fix", "repo": {"name": "r"}}, "body": "text"}
    assert records.references("github.get_pull_request", found) == {"head": {"ref": "fix", "sha": "a" * 40}}
    assert records.references("github.get_pull_request", {"head": "x"}) == {"head": "x"}
    # #2439: the state of a pull request read, as `contexts.store.pull_of_branch` finds it
    assert records.references("github.get_pull_request", {"state": "closed", "title": "t"}) == {"state": "closed"}
    issue = {"state": "open", "pull_request": True, "title": "t", "body": "text"}
    assert records.references("github.get_issue", issue) == {"state": "open", "pull_request": True}
    assert records.references("loki.query", {"entries": [{"line": "x"}]}) == {}
    assert records.references("dfx.debug", {"rows": [{"id": 1}]}) == {}
    branch = {"branch": "work", "sha": "b" * 40, "fork": "me/r"}
    assert records.references("github.create_branch", branch) == branch
    # of a push only the commit SHA (`contexts.involvement.head_of`) and the fork it moved (`involvement.target`); the
    # rest of its result stays sealed
    push = {"branch": "work", "sha": "c" * 40, "url": "https://github.com/o/r", "commits": [{"sha": "c" * 40}]}
    assert records.references("github.push", push) == {"sha": "c" * 40}
    assert records.references("github.push", {**push, "fork": "me/r"}) == {"sha": "c" * 40, "fork": "me/r"}


def test_the_id_of_the_heads_repository_stays_in_the_plain_column_alone() -> None:
    """`head_repo_id` (`records.DEVICE_ONLY`, Review 2 of #4423): the plain `result` column keeps it for the five types
    `contexts.store.pull_of_branch` matches by it where both sides name one; the session's answer, the event and the
    sealed result never name it (`records.stripped`), so no contract and no older guest, hub or runner sees a key it
    does not know."""
    for kind in (
        "github.push",
        "github.rebase",
        "github.create_pull_request",
        "github.get_pull_request",
        "github.merge_base",
    ):
        assert records.references(kind, {"head_repo_id": 42, "title": "t"}) == {"head_repo_id": 42}
    pull = {"number": 7, "url": "https://github.com/o/r/pull/7", "id": 9, "draft": True, "head_repo_id": 42}
    assert records.stripped(pull) == {"number": 7, "url": "https://github.com/o/r/pull/7", "id": 9, "draft": True}
    assert records.shaped("github.create_pull_request", records.stripped(pull))
    assert not records.shaped("github.create_pull_request", pull)  # why an older runner must never see it
    # `undecided_by` (`operations.creations`) likewise: kept on the device, in no answer
    undecided = {"number": 7, "existing": True, "undecided_by": ["01930000-0000-7000-8000-000000000001"]}
    assert records.references("github.create_pull_request", undecided) == undecided
    assert records.stripped(undecided) == {"number": 7, "existing": True}
    assert records.references("github.comment", {"head_repo_id": 42}) == {}


def test_no_path_out_of_the_device_names_a_device_only_key() -> None:
    """Red without the repair (Review 2 of #4439, finding 1): a duplicate of a `github.create_pull_request` whose
    original's sealed result does not open (another task key, or none) was answered from the plain references, with
    `head_repo_id`, against the result contract the guest checks. One rule now: every `Operation` read from the store
    is stripped (`records._row`), the answer of a duplicate is too whatever form its original is known by, and a
    central executor's copies and re-deliveries are (`central.operations.Executor`)."""
    plain = {"number": 7, "url": "https://github.com/o/r/pull/7", "id": 9, "draft": True, "head_repo_id": 42}
    row: dict[str, Any] = {field.name: None for field in dataclasses.fields(records.Operation)}
    row.update(id="01930005-0000-7000-8000-000000000001", task_id=TASK, type="github.create_pull_request")
    row.update(result=plain, result_ct=None, answer_ct=None)
    loaded = asyncio.run(records._row(row))
    assert loaded.result == records.stripped(plain)
    original = SimpleNamespace(id="d", duplicate_of="o", type="github.create_pull_request")
    answer = Pipeline.duplicate_answer(cast(Any, original), results.Outcome("succeeded", result=plain))
    assert answer["result"] == records.stripped(plain)
    assert records.shaped("github.create_pull_request", answer["result"])
    # a central executor's own copy, and the result it seals again for the guest's boot key - also from a copy kept
    # before the rule, which still names the key
    kem, boot = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    device, operation, session = (f"01930005-0000-7000-8000-00000000000{n}" for n in (2, 3, 4))
    executor = SimpleNamespace(kem=kem, device=device, _sign=lambda *_args: "sig")
    routed = SimpleNamespace(operation=operation, session=session, type="github.create_pull_request")
    routed.device, routed.boot_key = device, "boot"
    copy = central_operations.Executor._copy(cast(Any, executor), cast(Any, routed), plain, None)
    ids = {"executor": device, "operation_id": operation, "session_id": session}
    own = handover.result_fields(**ids, recipient=device)
    assert handover.open_result(kem, own, copy.result)[1] == records.stripped(plain)
    old = dataclasses.replace(
        copy, result=handover.seal_result(x25519_public_raw(kem), own, op_type=routed.type, result=plain)
    )
    sealed, _sig = central_operations.Executor._sealed_result(
        cast(Any, executor), x25519_public_raw(boot), operation, session, old
    )
    to_boot = handover.result_fields(**ids, recipient=handover.BOOT)
    assert handover.open_result(boot, to_boot, sealed)[1] == records.stripped(plain)


# `result->>'key'`, `result->'key'`, `result ? 'key'` (also with a table alias) in the runner's SQL
_RESULT_KEY = re.compile(r"\bresult\s*(?:->>?|\?)\s*'([a-z0-9_]+)'")


def test_every_result_key_the_runner_reads_in_sql_is_kept_in_plaintext() -> None:
    """A statement that finds rows by a key of `runner.operation.result` reads only what `records.references` keeps:
    every other key is sealed with the task's key (`result_ct`) and reads as NULL there."""
    kept = {key for keys in records.REFERENCES.values() for key in keys}
    source = Path(records.__file__).resolve().parents[1]
    read = {
        (path.relative_to(source).as_posix(), key)
        for path in source.rglob("*.py")
        for key in _RESULT_KEY.findall(path.read_text(encoding="utf-8"))
    }
    assert read  # the scan sees the readers (`reviews.store`, `github.keeper`, ...)
    assert sorted((path, key) for path, key in read if key not in kept) == []


def test_every_result_key_the_involvement_reads_is_kept_in_plaintext() -> None:
    """`contexts.involvement` reads the plain `result` column of its operations (`contexts.store.involvement_work`):
    each key it reads is kept for its type, so an up-to-date `github.merge_base` stays no involvement (Review 2 of
    16fe066e). `involvement.written` reads the whole result of the `succeeded` transition instead, never the column."""
    read = {
        ("github.create_pull_request", "number"),
        ("github.create_pull_request", "existing"),
        ("github.rebase", "upstream"),
        ("github.push", "fork"),  # `involvement._branched`: the repository the push moved, by its name
        ("github.push", "head_repo_id"),  # the same by its GitHub ID, which decides where both sides name one
        ("github.rebase", "head_repo_id"),  # the same (Review 2 of #4423)
        ("github.push", "head_repo_id_kept"),  # the ID came from the cache: excludes only a nameless head (#4454)
        ("github.rebase", "head_repo_id_kept"),
        ("github.push", "sha"),  # `involvement.head_of`
        ("github.rebase", "new_sha"),  # `involvement.head_of`
        *((kind, "up_to_date") for kind in involvement.UNMOVED),
    }
    readers = (involvement.target, involvement._branched, involvement.head_of, involvement.register)
    source = "".join(inspect.getsource(reader) for reader in readers)
    assert set(re.findall(r'result\.get\("([a-z_]+)"\)', source)) == {key for _kind, key in read}
    assert sorted(pair for pair in read if pair[1] not in records.REFERENCES.get(pair[0], ())) == []
    assert records.references("github.merge_base", {"branch": "b", "up_to_date": True, "conflicts": []}) == {
        "branch": "b",
        "up_to_date": True,
    }
