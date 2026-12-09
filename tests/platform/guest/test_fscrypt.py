"""U-GST-fscrypt (ADR-776 section 4): the fscrypt ioctls of the guest (`agent_guest.fscrypt`).

The ioctls are checked twice: with a fake `fcntl.ioctl` that decodes the structures the kernel reads (runs anywhere,
also as a normal user), and against a real ext4 file system with the `encrypt` feature on a loop device when the
test runs as root with `mkfs.ext4` (`AGENT_FSCRYPT_REAL=1`; the work VM of this change, never GitHub's runners)."""

from __future__ import annotations

import base64
import errno
import os
import secrets
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_guest import fscrypt


class FakeKernel:
    """Decodes what the module hands to `ioctl` and answers as the kernel does."""

    def __init__(self) -> None:
        self.keys: dict[bytes, bytes] = {}
        self.policies: dict[int, bytes] = {}
        self.fail: dict[int, int] = {}

    def ioctl(self, fd: int, request: int, arg: Any, mutate: bool = False) -> Any:
        if request in self.fail:
            raise OSError(self.fail[request], os.strerror(self.fail[request]))
        if request == fscrypt.ADD_KEY:
            raw = bytes(arg.raw)
            kind, _reserved = struct.unpack_from("=II", raw, 0)
            size = struct.unpack_from("=I", raw, 40)[0]
            assert (kind, size, mutate) == (fscrypt.KEY_SPEC_TYPE_IDENTIFIER, fscrypt.KEY_BYTES, True)
            key = raw[80 : 80 + size]
            identifier = (
                secrets.token_bytes(16)
                if key not in self.keys.values()
                else next(ident for ident, known in self.keys.items() if known == key)
            )
            self.keys[identifier] = key
            arg.raw = raw[:8] + identifier + raw[24:]
            return 0
        if request == fscrypt.SET_POLICY:
            version, contents, names, flags, _r, identifier = fscrypt._POLICY.unpack(arg)
            assert (version, contents, names, flags) == (2, 1, 4, 3)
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
        if request == fscrypt.GET_POLICY_EX:
            if os.fstat(fd).st_ino not in self.policies:
                raise OSError(errno.ENODATA, "no policy")
            return 0
        raise AssertionError(hex(request))


@pytest.fixture
def kernel(monkeypatch: pytest.MonkeyPatch) -> FakeKernel:
    fake = FakeKernel()
    monkeypatch.setattr("agent_guest.fscrypt.fcntl.ioctl", fake.ioctl)
    return fake


def test_a_session_folder_is_encrypted_under_its_key_and_the_key_goes(kernel: FakeKernel, tmp_path: Path) -> None:
    key = secrets.token_bytes(64)
    identifier = fscrypt.add_key(str(tmp_path), key)
    folder = tmp_path / "session"
    folder.mkdir()
    assert fscrypt.encrypted(str(folder)) is False
    fscrypt.set_policy(str(folder), identifier)
    assert fscrypt.encrypted(str(folder)) is True
    assert fscrypt.add_key(str(tmp_path), key) == identifier  # the same key again (`unlock`): the same identifier
    fscrypt.remove_key(str(tmp_path), identifier)
    fscrypt.remove_key(str(tmp_path), identifier)  # a key that is gone already is no error
    assert kernel.keys == {}


def test_refusals_name_the_step_and_the_error(kernel: FakeKernel, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="64 bytes"):
        fscrypt.add_key(str(tmp_path), b"short")
    kernel.fail[fscrypt.ADD_KEY] = errno.EPERM
    with pytest.raises(fscrypt.FscryptError) as refused:
        fscrypt.add_key(str(tmp_path), secrets.token_bytes(64))
    assert (refused.value.step, refused.value.code) == ("add_key", "EPERM")
    del kernel.fail[fscrypt.ADD_KEY]
    with pytest.raises(fscrypt.FscryptError) as refused:
        fscrypt.set_policy(str(tmp_path), bytes(16))  # no such key
    assert refused.value.code == "ENOKEY"
    kernel.fail[fscrypt.REMOVE_KEY] = errno.EACCES
    with pytest.raises(fscrypt.FscryptError):
        fscrypt.remove_key(str(tmp_path), bytes(16))
    kernel.fail[fscrypt.GET_POLICY_EX] = errno.EIO
    with pytest.raises(fscrypt.FscryptError):
        fscrypt.encrypted(str(tmp_path))
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(OSError, match="Not a directory"):  # never through a symbolic link
        fscrypt.set_policy(str(link), bytes(16))


@pytest.mark.skipif(
    os.environ.get("AGENT_FSCRYPT_REAL") != "1" or os.geteuid() != 0 or shutil.which("mkfs.ext4") is None,
    reason="a real ext4 file system with the encrypt feature needs root (AGENT_FSCRYPT_REAL=1)",
)
def test_on_a_real_file_system_nothing_of_a_session_is_on_the_disk_once_its_key_is_gone(tmp_path: Path) -> None:
    image, mount = tmp_path / "fs.img", tmp_path / "mnt"
    with open(image, "wb") as out:
        out.truncate(64 * 1024 * 1024)
    subprocess.run(["mkfs.ext4", "-q", "-O", "encrypt", str(image)], check=True)
    mount.mkdir()
    subprocess.run(["mount", "-o", "loop", str(image), str(mount)], check=True)
    try:
        key = secrets.token_bytes(64)
        identifier = fscrypt.add_key(str(mount), key)
        folder = mount / "session"
        folder.mkdir()
        fscrypt.set_policy(str(folder), identifier)
        (folder / "work").mkdir()
        (folder / "work" / "transcript.txt").write_text("SECRET TRANSCRIPT LINE\n" * 1000)
        os.sync()
        fscrypt.remove_key(str(mount), identifier)
        assert "work" not in os.listdir(folder)  # names are ciphertext without the key
        fscrypt.add_key(str(mount), key)  # the runner's `unlock` after a restart
        assert (folder / "work" / "transcript.txt").read_text().startswith("SECRET TRANSCRIPT LINE")
        fscrypt.remove_key(str(mount), identifier)
    finally:
        subprocess.run(["umount", str(mount)], check=True)
    assert b"SECRET TRANSCRIPT LINE" not in image.read_bytes()


def test_a_key_of_a_request_is_86_base64url_characters_of_64_bytes() -> None:
    key = secrets.token_bytes(64)
    text = base64.urlsafe_b64encode(key).rstrip(b"=").decode()
    assert fscrypt.decode_key(text) == key
    for bad in ("", text[:-1], text + "A", text[:-1] + "!", 42):
        with pytest.raises(ValueError, match="86 base64url"):
            fscrypt.decode_key(bad)  # type: ignore[arg-type]
