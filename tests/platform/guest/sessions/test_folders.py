"""U-GST-folders (ADR-776 section 4): a session's directory is encrypted with an fscrypt v2 policy under the key of its
start (`fs_key`), the key comes back with a resume, the staging of a restored context is encrypted with it, the
deferred initial prompt lies in the encrypted directory, and the purge removes the key.

The kernel is a fake (`FakeKernel`) that decodes the structures the module hands to `ioctl`; the module's own test
(`tests/platform/guest/test_fscrypt.py`) checks them against a real ext4 file system as well."""

from __future__ import annotations

import base64
import errno
import hashlib
import os
import secrets
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts, fscrypt, sessions
from agent_guest.control import ControlContext
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, request
from tests.platform.guest.sessions.test_contexts import exported_archive

RESUME = "01a1ee56-5e00-7003-8f1b-340691d99fd1"


class FakeKernel:
    """The fscrypt ioctls as the kernel answers them: keys by identifier, policies by inode."""

    def __init__(self) -> None:
        self.keys: dict[bytes, bytes] = {}
        self.added = 0
        self.policies: dict[int, bytes] = {}
        self.fail: dict[int, int] = {}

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
            del self.keys[identifier]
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
    assert manager.purge(SESSION) == "user_left"  # asked again: the folder stays until its key is gone
    assert Path(manager.paths.session_dir(SESSION)).exists()
    del kernel.fail[fscrypt.REMOVE_KEY]
    assert manager.purge(SESSION) is None
    assert kernel.keys == {}
    assert not Path(manager.paths.session_dir(SESSION)).exists()


def test_a_session_without_a_folder_key_is_purged_as_before(
    manager: sessions.SessionManager, kernel: FakeKernel, context: ControlContext
) -> None:
    manager.create(request())
    manager.stop(SESSION)
    context.journal.ack(context.journal.head)
    assert manager.purge(SESSION) is None
    assert kernel.policies == {}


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
