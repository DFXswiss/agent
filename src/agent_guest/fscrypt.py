"""Encrypted session folders (ADR-776 section 4): fscrypt v2 policies on the session directories of a workgroup VM,
under keys the runner derives from the task's key and destroys with it.

The kernel holds a key in the file system's keyring only (`add_key`, `FS_IOC_ADD_ENCRYPTION_KEY`); a directory's policy
(`set_policy`, v2: contents AES-256-XTS, file names AES-256-CTS, padding 32) is set while it is empty, so every file and
name below it is written encrypted. Removing the key (`remove_key`) evicts the plaintext from the caches; without the
key the directory's blocks - also the removed ones in the disk's free space - are ciphertext only. The same key added
again (after a restart of the VM) has the same identifier and opens the directory again. Every step goes through a
descriptor opened without following a symbolic link.
"""

from __future__ import annotations

import base64
import ctypes
import errno
import fcntl
import os
import shutil
import struct

KEY_BYTES = 64
KEY_TEXT = 86
"""The length of a key's base64url text (`decode_key`)."""
KEY_HEADER = "X-Folder-Key"
"""The header of a context stage and of a checkpoint's export that names the session's key (never in a URL)."""
IDENTIFIER_BYTES = 16
POLICY_V2 = 2
MODE_AES_256_XTS = 1
MODE_AES_256_CTS = 4
FLAGS_PAD_32 = 0x03
KEY_SPEC_TYPE_IDENTIFIER = 2
_KEY_SPEC = struct.Struct("=II32s")  # type, reserved, u (identifier in the first 16 bytes)
_POLICY = struct.Struct("=BBBB4s16s")
_ADD_TAIL = struct.Struct("=II32s")  # raw_size, key_id, reserved[8]
_REMOVE_TAIL = struct.Struct("=I20s")  # removal_status_flags, reserved[5]


def _ioc(direction: int, number: int, size: int) -> int:
    return (direction << 30) | (size << 16) | (ord("f") << 8) | number


_READ, _READ_WRITE = 2, 3
SET_POLICY = _ioc(_READ, 19, 12)  # declared with the v1 size for every policy version
ADD_KEY = _ioc(_READ_WRITE, 23, _KEY_SPEC.size + _ADD_TAIL.size)
REMOVE_KEY = _ioc(_READ_WRITE, 24, _KEY_SPEC.size + _REMOVE_TAIL.size)
GET_POLICY_EX = _ioc(_READ_WRITE, 22, 9)


class FscryptError(Exception):
    """A step the kernel refused (`code`: the errno name)."""

    def __init__(self, step: str, error: OSError) -> None:
        self.step = step
        self.code = errno.errorcode.get(error.errno or 0, "EIO")
        super().__init__(f"{step}: {self.code}")


def _fd(path: str) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)


def decode_key(text: str) -> bytes:
    """The key of a request (base64url without padding, `KEY_TEXT` characters); ValueError for anything else."""
    if not isinstance(text, str) or len(text) != KEY_TEXT:
        raise ValueError("an fscrypt key is 86 base64url characters")
    try:
        key = base64.urlsafe_b64decode(text + "==")
    except ValueError:  # binascii.Error
        key = b""
    if len(key) != KEY_BYTES or base64.urlsafe_b64encode(key).rstrip(b"=").decode() != text:
        raise ValueError("an fscrypt key is 86 base64url characters")
    return key


def add_key(mount: str, key: bytes) -> bytes:
    """Add a v2 key to the file system of `mount`; its identifier (the kernel's digest of the key)."""
    if len(key) != KEY_BYTES:
        raise ValueError("an fscrypt key is 64 bytes")
    head = _KEY_SPEC.pack(KEY_SPEC_TYPE_IDENTIFIER, 0, bytes(32)) + _ADD_TAIL.pack(len(key), 0, bytes(32))
    buffer = ctypes.create_string_buffer(head + key, len(head) + len(key))
    fd = _fd(mount)
    try:
        fcntl.ioctl(fd, ADD_KEY, buffer, True)
    except OSError as error:
        raise FscryptError("add_key", error) from None
    finally:
        os.close(fd)
        ctypes.memset(ctypes.addressof(buffer) + len(head), 0, len(key))
    return bytes(buffer.raw[8 : 8 + IDENTIFIER_BYTES])


def set_policy(directory: str, identifier: bytes) -> None:
    """Encrypt everything written below the empty `directory` under the key `identifier`."""
    policy = _POLICY.pack(POLICY_V2, MODE_AES_256_XTS, MODE_AES_256_CTS, FLAGS_PAD_32, bytes(4), identifier)
    fd = _fd(directory)
    try:
        fcntl.ioctl(fd, SET_POLICY, policy)
    except OSError as error:
        raise FscryptError("set_policy", error) from None
    finally:
        os.close(fd)


REMOVAL_FILES_BUSY = 0x1
"""`FSCRYPT_KEY_REMOVAL_STATUS_FLAG_FILES_BUSY`: the key left the keyring, but files still open keep it in use."""
REMOVAL_OTHER_USERS = 0x2
"""`FSCRYPT_KEY_REMOVAL_STATUS_FLAG_OTHER_USERS`: only this user's claim went, another user's keeps the key."""


def remove_key(mount: str, identifier: bytes) -> bool:
    """Remove the key from the file system (its files' plaintext leaves the caches); True when it is gone completely
    (a key that is not there counts as gone), False when the kernel removed it only in part (files still in use, or
    another user's claim) - the caller asks again later."""
    arg = bytearray(
        _KEY_SPEC.pack(KEY_SPEC_TYPE_IDENTIFIER, 0, identifier + bytes(16)) + _REMOVE_TAIL.pack(0, bytes(20))
    )
    fd = _fd(mount)
    try:
        fcntl.ioctl(fd, REMOVE_KEY, arg, True)
    except OSError as error:
        if error.errno != errno.ENOKEY:
            raise FscryptError("remove_key", error) from None
        return True
    finally:
        os.close(fd)
    flags = _REMOVE_TAIL.unpack_from(arg, _KEY_SPEC.size)[0]
    return not flags & (REMOVAL_FILES_BUSY | REMOVAL_OTHER_USERS)


def policy_identifier(directory: str) -> bytes | None:
    """The identifier of the key of `directory`'s v2 policy; None for a directory without a policy (or with another
    version) and for one that is not there."""
    arg = bytearray(struct.pack("=Q", _POLICY.size) + bytes(_POLICY.size))  # policy_size, then the policy
    try:
        fd = _fd(directory)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise FscryptError("get_policy", error) from None
    try:
        fcntl.ioctl(fd, GET_POLICY_EX, arg, True)
    except OSError as error:
        if error.errno in (errno.ENODATA, errno.ENOTTY, errno.EOPNOTSUPP):
            return None
        raise FscryptError("get_policy", error) from None
    finally:
        os.close(fd)
    version, *_modes, identifier = _POLICY.unpack_from(arg, 8)
    return identifier if version == POLICY_V2 else None


def encrypted(directory: str) -> bool:
    """Whether `directory` has an encryption policy of this module (v2)."""
    return policy_identifier(directory) is not None


def drop(mount: str, directory: str, *, keep_key: bool = False) -> bool:
    """Remove `directory` (a session folder or a staging) and then the key of its policy from the file system,
    unless `keep_key` (another directory with the same key is in use); True when both went, False when the kernel
    kept the key (`remove_key`, or a refusal) - the caller asks again. A directory without a policy is only
    removed."""
    try:
        identifier = policy_identifier(directory)
    except FscryptError:
        identifier = None
    shutil.rmtree(directory, ignore_errors=True)
    if identifier is None or keep_key:
        return True
    try:
        return remove_key(mount, identifier)
    except FscryptError:
        return False
