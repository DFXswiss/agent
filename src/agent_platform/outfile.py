"""A file a command writes at the path its `--output` names: always a new file with mode 0600, put in the place of a
former one when it is complete. The new file shares neither the mode nor the other names of the former one. A link and
everything that is no plain file are refused."""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from collections.abc import Iterator
from typing import BinaryIO

from agent_platform.errors import PlatformError


def _unwritable(path: str) -> PlatformError:
    return PlatformError("invalid_argument", reason="output_unwritable", file=path)


@contextlib.contextmanager
def created(path: str) -> Iterator[BinaryIO]:
    """The new file for `path`; it takes that place when the block ends, and nothing is left of it when the block
    fails. `invalid_argument` `output_unwritable` when it cannot be written."""
    part = os.path.join(os.path.dirname(path), f".{secrets.token_hex(8)}.part")
    try:
        with contextlib.suppress(FileNotFoundError):
            if not stat.S_ISREG(os.lstat(path).st_mode):
                raise _unwritable(path)
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise _unwritable(path) from None
    try:
        with os.fdopen(descriptor, "wb") as handle:
            yield handle
        os.replace(part, path)
    except BaseException as error:
        with contextlib.suppress(OSError):
            os.unlink(part)
        if isinstance(error, OSError):
            raise _unwritable(path) from None
        raise


def write(path: str, data: bytes) -> None:
    """`data` as the new file `path` (`created`)."""
    with created(path) as handle:
        handle.write(data)
