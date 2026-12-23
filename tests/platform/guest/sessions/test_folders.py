"""U-GST-folders (ADR-776 section 4): a session's directory is encrypted with an fscrypt v2 policy under the key of its
start (`fs_key`), the key comes back with a resume, the staging of a restored context is encrypted with it, the
deferred initial prompt lies in the encrypted directory, and the purge removes the key.

The kernel is a fake (`FakeKernel`) that decodes the structures the module hands to `ioctl`; the module's own test
(`tests/platform/guest/test_fscrypt.py`) checks them against a real ext4 file system as well."""

from __future__ import annotations

import base64
import errno
import hashlib
import json
import os
import secrets
import struct
import time
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts, files, fscrypt, journalseal, prompts, sessions
from agent_guest.control import ControlContext
from agent_guest.journal import JournalError
from agent_guest.state import StateError
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, request
from tests.platform.guest.sessions.test_contexts import LIMITS, OLD, build_session, exported_archive

RESUME = "01a1ee56-5e00-7003-8f1b-340691d99fd1"
PROMPT = "01a1ee56-5e00-7003-8f1b-340691d99fd2"


class FakeKernel:
    """The fscrypt ioctls as the kernel answers them: keys by identifier, policies by inode."""

    def __init__(self) -> None:
        self.keys: dict[bytes, bytes] = {}
        self.added = 0
        self.policies: dict[int, bytes] = {}
        self.fail: dict[int, int] = {}
        self.busy = False

    def ioctl(self, fd: int, request: int, arg: Any, mutate: bool = False) -> Any:
        if request in self.fail:
            raise OSError(self.fail[request], os.strerror(self.fail[request]))
        if request == fscrypt.ADD_KEY:
            raw = bytes(arg.raw)
            key = raw[80 : 80 + fscrypt.KEY_BYTES]
            identifier = hashlib.sha256(key).digest()[:16]  # the kernel's identifier follows from the key alone
            self.keys[identifier] = key
            self.added += 1
            arg.raw = raw[:8] + identifier + raw[24:]
            return 0
        if request == fscrypt.SET_POLICY:
            identifier = fscrypt._POLICY.unpack(arg)[5]
            if identifier not in self.keys:
                raise OSError(errno.ENOKEY, "no key")
            self.policies[os.fstat(fd).st_ino] = identifier
            return 0
        if request == fscrypt.REMOVE_KEY:
            identifier = bytes(arg[8:24])
            if identifier not in self.keys:
                raise OSError(errno.ENOKEY, "no key")
            if self.busy:  # files still in use: removed only in part
                arg[40:44] = struct.pack("=I", fscrypt.REMOVAL_FILES_BUSY)
                return 0
            del self.keys[identifier]
            return 0
        if request == fscrypt.GET_POLICY_EX:
            found = self.policies.get(os.fstat(fd).st_ino)
            if found is None:
                raise OSError(errno.ENODATA, "no policy")
            arg[8:32] = fscrypt._POLICY.pack(2, 1, 4, 3, bytes(4), found)
            return 0
        raise AssertionError(hex(request))


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> FakeKernel:
    fake = FakeKernel()
    monkeypatch.setattr("agent_guest.fscrypt.fcntl.ioctl", fake.ioctl)
    return fake


def key_text(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).rstrip(b"=").decode()


def test_a_session_folder_is_encrypted_with_its_key_from_the_start_and_unlocked_on_a_resume(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    key = secrets.token_bytes(64)
    manager.create(request(fs_key=key_text(key)))
    base = Path(manager.paths.session_dir(SESSION))
    [identifier] = kernel.keys
    assert kernel.policies == {base.stat().st_ino: identifier}  # the base itself, before anything was written in it
    assert manager._meta(SESSION)["folder_key"] == identifier.hex()
    assert Path(manager._deferred_file(SESSION)).parent == base  # the deferred prompt lies in the encrypted folder
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    kernel.keys.clear()  # a restart of the VM: the kernel lost the key
    resumed = request(fs_key=key_text(key), resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    manager.create(resumed)
    assert kernel.keys == {identifier: key}
    assert manager._meta(SESSION)["folder_key"] == identifier.hex()


def test_the_journal_of_a_session_with_a_folder_key_is_sealed_with_the_key_in_its_folder(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    """ADR-776 section 4: the start puts the session's journal key into its encrypted base and installs the manager's
    keys on the journal; every record of the session with content is sealed from then on, its states stay in clear; a
    restarted VM (key and file gone until
    the resume) writes no content; the resume brings the key back; the purge takes it from the process."""
    key = secrets.token_bytes(64)
    manager.create(request(fs_key=key_text(key)))
    assert context.journal.sealer is manager.sealer
    base = Path(manager.paths.session_dir(SESSION))
    journal_key = journalseal.journal_key(key)
    assert (base / journalseal.KEY_FILE).read_bytes() == journal_key
    output = {"message_id": "m1", "role": "assistant", "text": "secret", "turn": 1}
    context.journal.append("session.output", output, SESSION)
    records, _ = context.journal.read(after=0, limit=100)
    mine = [record for record in records if record["session_id"] == SESSION]
    [sealed] = [record for record in mine if record["kind"] == "session.output"]
    assert json.loads(journalseal.open_text(journal_key, SESSION, "session.output", sealed["body"]["sealed"])) == output
    assert all(record["body"].get("state") for record in mine if record["kind"] == "session.state")  # in clear
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    (base / journalseal.KEY_FILE).unlink()  # a restart of the VM: the folder does not open
    manager.sealer.forget(SESSION)
    kernel.keys.clear()
    with pytest.raises(JournalError, match="folder_locked"):
        context.journal.append(
            "session.output", {"message_id": "m1", "role": "assistant", "text": "x", "turn": 1}, SESSION
        )
    resumed = request(fs_key=key_text(key), resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    manager.create(resumed)
    assert (base / journalseal.KEY_FILE).read_bytes() == journal_key  # written anew
    manager.stop(SESSION)
    context.journal.ack(context.journal.head)
    assert manager.purge(SESSION) is None
    assert manager.sealer.key(SESSION) is None


def test_a_resume_whose_journal_key_cannot_be_written_fails(
    manager: sessions.SessionManager, kernel: FakeKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = key_text(secrets.token_bytes(64))
    manager.create(request(fs_key=key))
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")

    def full(base: str, key: bytes) -> None:
        raise OSError(errno.ENOSPC, "no space")

    monkeypatch.setattr(journalseal, "write_key", full)
    manager.sealer.forget(SESSION)
    (Path(manager.paths.session_dir(SESSION)) / journalseal.KEY_FILE).unlink()
    resumed = request(fs_key=key, resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(resumed)


def test_a_resume_without_a_key_keeps_the_identifier_and_a_start_without_one_encrypts_nothing(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    [identifier] = kernel.keys
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    resumed = request(resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    manager.create(resumed)
    assert manager._meta(SESSION)["folder_key"] == identifier.hex()
    assert kernel.added == 1


def test_a_key_the_kernel_refuses_fails_the_start_and_leaves_nothing(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    kernel.fail[fscrypt.ADD_KEY] = errno.EOPNOTSUPP  # a file system without the encrypt feature
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    assert not Path(manager.paths.session_dir(SESSION)).exists()
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(request(session_id=RESUME, fs_key="not-a-key"))


def test_a_resume_whose_key_the_kernel_refuses_fails(manager: sessions.SessionManager, kernel: FakeKernel) -> None:
    key = key_text(secrets.token_bytes(64))
    manager.create(request(fs_key=key))
    manager.start(SESSION)
    manager.stop(SESSION, "suspended")
    kernel.fail[fscrypt.ADD_KEY] = errno.EIO
    resumed = request(fs_key=key, resume_claude_session_id=RESUME)
    resumed.pop("initial_prompt")
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(resumed)


def test_the_purge_removes_the_key_and_waits_while_the_kernel_refuses(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    manager.stop(SESSION)
    context.journal.ack(context.journal.head)
    kernel.fail[fscrypt.REMOVE_KEY] = errno.EBUSY
    assert manager.purge(SESSION) == "key_left"  # asked again: the folder stays until its key is gone
    assert Path(manager.paths.session_dir(SESSION)).exists()
    del kernel.fail[fscrypt.REMOVE_KEY]
    kernel.busy = True  # removed only in part (files still in use): asked again as well
    assert manager.purge(SESSION) == "key_left"
    assert kernel.keys
    assert Path(manager.paths.session_dir(SESSION)).exists()
    kernel.busy = False
    assert manager.purge(SESSION) is None
    assert kernel.keys == {}
    assert not Path(manager.paths.session_dir(SESSION)).exists()


def test_a_start_that_fails_after_its_folder_was_encrypted_takes_the_key_with_it(
    manager: sessions.SessionManager, kernel: FakeKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.EPERM, "refused")

    monkeypatch.setattr(manager.system, "chown", refuse)
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    assert kernel.keys == {}
    assert not Path(manager.paths.session_dir(SESSION)).exists()


def test_a_policy_the_kernel_refuses_takes_the_added_key_with_it(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    kernel.fail[fscrypt.SET_POLICY] = errno.EIO
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    assert kernel.keys == {}
    kernel.fail[fscrypt.REMOVE_KEY] = errno.EIO  # also when the key cannot be removed: the refusal stays
    with pytest.raises(sessions.SessionError, match="sandbox_failed"):
        manager.create(request(session_id=RESUME, fs_key=key_text(secrets.token_bytes(64))))


def test_a_staging_that_is_never_used_takes_its_key_with_it(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, kernel: FakeKernel
) -> None:
    raw = exported_archive(manager, context, control_client)
    before = set(kernel.keys)
    headers = {"Content-Type": "application/x-tar", fscrypt.KEY_HEADER: key_text(secrets.token_bytes(64))}
    assert control_client.request("POST", f"/v1/contexts/{RESUME}/stage", raw=raw, headers=headers).status == 200
    assert set(kernel.keys) > before
    with pytest.raises(StateError, match="not_found"):  # the purge of a session the guest never started
        manager.purge(RESUME)
    assert set(kernel.keys) == before
    assert control_client.request("POST", f"/v1/contexts/{RESUME}/stage", raw=raw, headers=headers).status == 200
    kernel.busy = True
    assert manager.purge(RESUME) == "key_left"  # asked again while the kernel keeps it
    kernel.busy = False
    root = manager.paths.sessions_root
    assert control_client.request("POST", f"/v1/contexts/{RESUME}/stage", raw=raw, headers=headers).status == 200
    assert contexts.prune(root, time.time() + contexts.STAGE_TTL_SECONDS + 1) == [RESUME]  # never used: pruned
    assert set(kernel.keys) == before


def test_a_staging_whose_session_folder_uses_the_same_key_leaves_the_key(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    root = manager.paths.sessions_root
    key = secrets.token_bytes(64)
    staging = Path(contexts.stage_root(root)) / RESUME
    staging.mkdir(parents=True)
    identifier = fscrypt.add_key(root, key)
    fscrypt.set_policy(str(staging), identifier)
    (Path(root) / RESUME).mkdir()  # the session's own directory, encrypted with the same key
    assert contexts.drop_session(root, RESUME) is True
    assert not staging.exists()
    assert identifier in kernel.keys  # the session's purge removes it
    staging.mkdir()
    fscrypt.set_policy(str(staging), identifier)
    (Path(root) / RESUME).rmdir()
    assert contexts.drop_session(root, RESUME) is True
    assert identifier not in kernel.keys
    assert contexts.drop_session(root, RESUME) is True  # nothing there: nothing to do


def test_an_unfinished_extraction_names_its_session_and_takes_its_key_with_it(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    root = manager.paths.sessions_root
    unfinished = Path(contexts.stage_root(root)) / f"{contexts.NEW_PREFIX}{RESUME}.0123abcd"
    unfinished.mkdir(parents=True)
    identifier = fscrypt.add_key(root, secrets.token_bytes(64))
    fscrypt.set_policy(str(unfinished), identifier)
    assert contexts.prune(root, time.time() + contexts.STAGE_TTL_SECONDS + 1) == [unfinished.name]
    assert identifier not in kernel.keys


def test_the_export_of_an_ended_session_brings_its_folder_key_back(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, kernel: FakeKernel
) -> None:
    """After a restart of the VM only a start or resume brings the key; the checkpoint of an ended session names it."""
    build_session(manager, context)
    key = secrets.token_bytes(64)
    path = f"/v1/sessions/{OLD}/context/export"
    reply = control_client.request("POST", path, LIMITS, headers={fscrypt.KEY_HEADER: key_text(key)})
    assert reply.status == 200
    assert key in kernel.keys.values()
    bad = control_client.request("POST", path, LIMITS, headers={fscrypt.KEY_HEADER: "short"})
    assert bad.json() == {"error": "request_invalid"}
    kernel.fail[fscrypt.ADD_KEY] = errno.EIO
    refused = control_client.request("POST", path, LIMITS, headers={fscrypt.KEY_HEADER: key_text(key)})
    assert refused.status == 503
    assert refused.json()["error"] == "unavailable"
    del kernel.fail[fscrypt.ADD_KEY]
    assert control_client.request("POST", path, LIMITS).status == 200  # an older runner: no key, as before


def test_an_ended_session_whose_key_the_kernel_keeps_is_removed_by_a_later_run(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    manager.stop(SESSION)
    [session] = [found for found in [context.state.session(SESSION)] if found is not None]
    kernel.busy = True
    assert manager._remove(session) is False  # the cleanup asks again
    assert Path(manager.paths.session_dir(SESSION)).exists()
    kernel.busy = False
    assert manager._remove(session) is True
    assert kernel.keys == {}


def test_a_late_answer_of_a_session_removed_while_its_folder_was_locked_is_never_stored_in_clear(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    """The cleanup removes an ended session whose folder a restart of the VM locked (its key never in the restarted
    control process) while one of its calls is pending: neither that process nor a later one stores the late answer
    in clear - the session's mark keeps it locked until its purge removes the mark with its rows."""
    assert journalseal.MARK_DIR == sessions.META_DIR  # the control process's first sealer marks where the manager does
    manager.create(request(fs_key=key_text(secrets.token_bytes(64))))
    manager.start(SESSION)
    pending_id = context.pending.create(SESSION, "query", {"tool": "list_tasks", "arguments": {}})
    manager.stop(SESSION)
    mark = Path(manager.paths.meta_dir) / (SESSION + journalseal.MARK_SUFFIX)
    assert mark.exists()
    (Path(manager.paths.session_dir(SESSION)) / journalseal.KEY_FILE).unlink()  # a restart of the VM: locked
    kernel.keys.clear()

    def restarted() -> journalseal.Sealer:
        return journalseal.Sealer(manager.paths.session_dir, manager.encrypted, marks=manager.paths.meta_dir)

    manager.sealer = context.journal.sealer = restarted()  # a new control process: no key known
    [session] = [found for found in [context.state.session(SESSION)] if found is not None]
    assert manager._remove(session) is True
    assert not Path(manager.paths.session_dir(SESSION)).exists()
    assert not Path(manager._meta_file(SESSION)).exists()
    late = {"status": "ok", "result": {"text": "LOG LINE OF A PRODUCTION SERVICE"}}
    for sealer in (manager.sealer, restarted()):  # this process, and the next one after a restart
        context.journal.sealer = sealer
        assert sealer.locked(SESSION)
        with pytest.raises(StateError, match="not_found"):
            context.pending.answer(pending_id, late)
    context.journal.ack(context.journal.head)
    assert manager.purge(SESSION) is None
    assert not mark.exists()
    with pytest.raises(StateError, match="not_found"):  # its rows are gone with the mark
        context.pending.answer(pending_id, late)


def test_a_stage_whose_key_the_kernel_refuses_or_whose_session_folder_exists_keeps_other_keys(
    manager: sessions.SessionManager, kernel: FakeKernel
) -> None:
    root = manager.paths.sessions_root
    staging = Path(contexts.stage_root(root)) / "new"
    staging.mkdir(parents=True)
    kernel.fail[fscrypt.ADD_KEY] = errno.EPERM  # nothing was added: nothing to remove
    with pytest.raises(files.FilesError, match="unavailable"):
        contexts._encrypt_staging(root, str(staging), RESUME, secrets.token_bytes(64))
    del kernel.fail[fscrypt.ADD_KEY]
    (Path(root) / RESUME).mkdir()  # the session's folder uses the key: it stays
    kernel.fail[fscrypt.SET_POLICY] = errno.EIO
    with pytest.raises(files.FilesError, match="unavailable"):
        contexts._encrypt_staging(root, str(staging), RESUME, secrets.token_bytes(64))
    assert len(kernel.keys) == 1
    (Path(root) / RESUME).rmdir()
    kernel.fail[fscrypt.REMOVE_KEY] = errno.EIO  # a key that cannot be removed: the refusal stays
    with pytest.raises(files.FilesError, match="unavailable"):
        contexts._encrypt_staging(root, str(staging), RESUME, secrets.token_bytes(64))


def test_a_stage_whose_policy_the_kernel_refuses_takes_the_added_key_with_it(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, kernel: FakeKernel
) -> None:
    raw = exported_archive(manager, context, control_client)
    before = set(kernel.keys)
    kernel.fail[fscrypt.SET_POLICY] = errno.EIO
    headers = {"Content-Type": "application/x-tar", fscrypt.KEY_HEADER: key_text(secrets.token_bytes(64))}
    reply = control_client.request("POST", f"/v1/contexts/{RESUME}/stage", raw=raw, headers=headers)
    assert reply.json()["error"] == "unavailable"
    assert set(kernel.keys) == before
    assert not list(Path(contexts.stage_root(manager.paths.sessions_root)).iterdir())


def test_a_session_without_a_folder_key_is_purged_as_before(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    manager.create(request())
    manager.stop(SESSION)
    context.journal.ack(context.journal.head)
    assert manager.purge(SESSION) is None
    assert kernel.policies == {}


def test_the_purge_takes_the_count_and_the_turns_of_the_session(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    """#2335 (Review 1 of #2335 at 5706a02, finding 5): `SessionManager.purge` calls `prompts.forget` - the count a
    start with `accepted_turns` wrote (`turns:`) and the turn a continuation's row held (`turn_hold:`) are gone."""
    manager.create(request(accepted_turns=3))
    prompts.PromptRegistry(context.journal, context.state).register(SESSION, PROMPT, "Go on.", None, 3)
    manager.stop(SESSION)
    context.journal.ack(context.journal.head)
    assert manager.purge(SESSION) is None
    with context.journal.transaction() as db:
        left = db.execute("SELECT key FROM guest_meta WHERE key LIKE 'turn%'").fetchall()
    assert left == []


def test_the_staging_of_a_restored_context_is_encrypted_with_the_key_of_the_header(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, kernel: FakeKernel
) -> None:
    raw = exported_archive(manager, context, control_client)
    key = secrets.token_bytes(64)
    reply = control_client.request(
        "POST",
        f"/v1/contexts/{RESUME}/stage",
        raw=raw,
        headers={"Content-Type": "application/x-tar", fscrypt.KEY_HEADER: key_text(key)},
    )
    assert reply.status == 200
    staged = Path(contexts.stage_root(manager.paths.sessions_root)) / RESUME
    identifier = next(ident for ident, known in kernel.keys.items() if known == key)
    assert kernel.policies[staged.stat().st_ino] == identifier  # the renamed directory keeps its policy
    bad = control_client.request(
        "POST",
        f"/v1/contexts/{RESUME}/stage",
        raw=raw,
        headers={"Content-Type": "application/x-tar", fscrypt.KEY_HEADER: "short"},
    )
    assert bad.json() == {"error": "request_invalid"}
    kernel.fail[fscrypt.SET_POLICY] = errno.EIO
    refused = control_client.request(
        "POST",
        f"/v1/contexts/{RESUME}/stage",
        raw=raw,
        headers={"Content-Type": "application/x-tar", fscrypt.KEY_HEADER: key_text(key)},
    )
    assert refused.json()["error"] == "unavailable"
