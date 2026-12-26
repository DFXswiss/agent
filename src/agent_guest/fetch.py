"""A repository archive fetched by the session VM itself (03-api.md section 7.1 ``files/fetch``, guest change
``GUEST-FILES-FETCH``; ADR-2020 package ML-06, the pattern of D-2020-14). Standard library only.

The runner resolves the ref of a ``github.checkout`` to its commit, asks GitHub for the commit's tarball without
following the redirect and hands the control process only that short-lived link of GitHub's codeload host, which carries
its own grant for that one archive. No credential of the runner enters the VM, and the repository's bytes no longer
pass through the runner's event loop (``agent_runner.github.checkout``).

* ``link_ok(url)``: ``https``, exactly the host ``CODELOAD`` (no port, no user info), printable ASCII without a
  backslash, at most ``URL_MAX`` characters; anything else is ``request_invalid`` with the cause ``link_refused``
  before anything is fetched.
* ``download(url, out)``: one ``GET`` with ``http.client``, which reads no proxy of the environment and follows no
  redirect: an answer other than ``200`` is ``unavailable`` with the cause ``fetch_refused``; a failed connection, TLS
  handshake or read, or the end of ``DEADLINE_S``, is ``unavailable`` with the cause ``fetch_failed``. At most
  ``MAX_ARCHIVE_BYTES`` (512 MiB, ``size_exceeded``), written to a file of a staging directory inside the root-owned
  session directory (``files.make_stage``), which the session can neither list nor read.
* ``install(session, dir, archive, object_format, guard=)``: the archive is read as an untrusted gzip tar and
  rewritten as a plain tar on the fly (``Repacked``), with the rules of the runner's ``tarsafe.repack``: one top
  directory shared by every member, which is stripped (``path_invalid`` otherwise); absolute, ``..``, empty and ``.git``
  segments, control characters and backslashes are ``path_invalid``; links, devices and FIFOs are skipped and counted,
  and so is every member with a protected name (``files.PROTECTED``, the instruction and configuration files of the
  session's program); a sparse member or the same path twice is ``request_invalid`` with the cause ``archive_invalid``,
  and so is an archive that is no gzip tar or ends early; more than ``files.MAX_ENTRIES`` members, more than
  ``MAX_ARCHIVE_BYTES`` of content or of plain tar, or an extended header over ``files.MAX_HEADER`` is
  ``size_exceeded``. Files become ``0600``, ``0700`` where the owner may execute them (git's ``100755``, HOT-62),
  directories ``0700``. The plain tar goes straight into ``files.import_tar`` (``replace=true``, the workspace scanner's
  ``guard``, one rename), so nothing of it is written twice; the move into place happens only after the whole archive
  was read without a refusal.
* The answer is ``{files, bytes, skipped, listing}``: the counts of the import, the members left out, and per file its
  path below ``dir``, its git blob in ``object_format`` (``sha1`` or ``sha256``, the format of the commit's ID) and
  git's mode, which the runner records as the workspace's base (``merge_prep``, ``gittree``) without reading the
  files again.
"""

from __future__ import annotations

import hashlib
import http.client
import os
import ssl
import tarfile
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, nullcontext
from typing import IO, Any, BinaryIO
from urllib.parse import urlsplit

from agent_guest import files
from agent_guest.state import Session

CODELOAD = "codeload.github.com"
"""The only host a link may name: GitHub's archive host, whose links carry their own grant for one archive."""
URL_MAX = 4096
MAX_ARCHIVE_BYTES = files.MAX_IMPORT_BYTES
"""The bound of the downloaded archive, of its content and of the plain tar (512 MiB, as the runner's checkout)."""
READ_TIMEOUT_S = 60.0
"""The bound of one connect or read of the download."""
DEADLINE_S = 540.0
"""The bound of the whole download: below the runner's 600 s for the call (`guestlink.client.FILES_TIMEOUT_S`)."""
CHUNK = files.CHUNK
USER_AGENT = "agent-guest"
ARCHIVE = "archive.tar.gz"
OBJECT_FORMATS = frozenset({"sha1", "sha256"})
END = b"\0" * (2 * tarfile.BLOCKSIZE)
_FORBIDDEN_SEGMENTS = frozenset({"", ".", ".."})


def link_ok(url: object) -> bool:
    """Whether the control process follows `url` (module docstring)."""
    if not isinstance(url, str) or not url or len(url) > URL_MAX:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.netloc == CODELOAD
        and parts.username is None
        and parts.password is None
        and port is None
        and all("!" <= char <= "~" and char != "\\" for char in url)  # printable ASCII, as the contract's pattern
    )


def _connection(host: str) -> http.client.HTTPConnection:
    """The connection of a download: TLS with the system's trust store; tests replace it."""
    return http.client.HTTPSConnection(host, timeout=READ_TIMEOUT_S, context=ssl.create_default_context())


def _failed() -> files.FilesError:
    return files.FilesError("unavailable", cause="fetch_failed")


def download(url: str, out: IO[bytes], *, limit: int = MAX_ARCHIVE_BYTES, deadline_s: float = DEADLINE_S) -> int:
    """Write the answer of one `GET url` to `out` (module docstring); the number of bytes."""
    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    end = time.monotonic() + deadline_s
    connection = _connection(str(parts.hostname))
    try:
        try:
            connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            response = connection.getresponse()
        except (OSError, http.client.HTTPException):
            raise _failed() from None
        if response.status != 200:
            raise files.FilesError("unavailable", cause="fetch_refused")
        total = 0
        while True:
            try:
                chunk = response.read(CHUNK)
            except (OSError, http.client.HTTPException):
                raise _failed() from None
            if not chunk:
                return total
            total += len(chunk)
            if total > limit:
                raise files.FilesError("size_exceeded")
            if time.monotonic() > end:
                raise _failed()
            out.write(chunk)
    finally:
        connection.close()


def safe_path(name: str) -> str | None:
    """The relative path of a member name as the runner's `tarsafe.safe_path` reads it; None for the root (`.`)."""
    if name in (".", "./"):
        return None
    path = name.removeprefix("./").removesuffix("/")
    if not path or path.startswith("/") or any(ord(char) < 0x20 or char in "\x7f\\" for char in path):
        raise files.FilesError("path_invalid")
    for segment in path.split("/"):
        if segment in _FORBIDDEN_SEGMENTS or segment.casefold() == ".git":
            raise files.FilesError("path_invalid")
    return path


def protected(path: str) -> bool:
    """Whether a segment of `path` is a protected name (`files.PROTECTED`, case-insensitive)."""
    return any(segment.casefold() in files.PROTECTED for segment in path.split("/"))


def _invalid() -> files.FilesError:
    return files.FilesError("request_invalid", cause="archive_invalid")


def _header(path: str, member: tarfile.TarInfo) -> bytes:
    """The plain-tar header of a member as `tarsafe.repack` writes it (owner and time 0, modes 0600/0700)."""
    info = tarfile.TarInfo(path)
    if member.isdir():
        info.type, info.mode, info.size = tarfile.DIRTYPE, files.DIR_MODE, 0
    else:
        info.type, info.size = tarfile.REGTYPE, member.size
        info.mode = files.EXEC_MODE if member.mode & 0o100 else files.FILE_MODE
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info.tobuf(tarfile.PAX_FORMAT, "utf-8", "surrogateescape")


class Repacked:
    """The plain tar of an untrusted gzip tar, produced while it is read (module docstring); a readable stream for
    `files.import_tar`. A refusal is kept in `error` (the import may report it as its own `request_invalid`), and
    `finished` says that the end of the archive was produced."""

    def __init__(self, source: BinaryIO, object_format: str) -> None:
        if object_format not in OBJECT_FORMATS:
            raise files.FilesError("request_invalid")
        self.object_format = object_format
        self.listing: list[dict[str, str]] = []
        self.skipped = 0
        self.produced = 0
        self.finished = False
        self.error: files.FilesError | None = None
        self._pieces = self._plain(source)
        self._buffer = bytearray()

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self._buffer) < size:
            try:
                piece = next(self._pieces)
            except StopIteration:
                break
            except files.FilesError as error:
                self.error = error
                raise
            self.produced += len(piece)
            if self.produced > MAX_ARCHIVE_BYTES:
                self.error = files.FilesError("size_exceeded")
                raise self.error
            self._buffer += piece
        cut = len(self._buffer) if size < 0 else min(size, len(self._buffer))
        data = bytes(self._buffer[:cut])
        del self._buffer[:cut]
        return data

    def _plain(self, source: BinaryIO) -> Iterator[bytes]:
        # A tar error escapes `_members` only from opening or closing the stream: every read inside is turned into
        # `archive_invalid` (or another refusal) where it happens.
        try:
            with tarfile.open(fileobj=source, mode="r|gz", tarinfo=files.CappedInfo) as archive:
                yield from self._members(archive)
        except (tarfile.TarError, OSError, EOFError):
            raise _invalid() from None
        self.finished = True
        yield END

    def _members(self, archive: tarfile.TarFile) -> Iterator[bytes]:
        seen: set[str] = set()
        top: str | None = None
        count = content = 0
        while True:
            try:
                member = archive.next()
            except (tarfile.TarError, OSError, EOFError):
                raise _invalid() from None
            if member is None:
                return
            count += 1
            if count > files.MAX_ENTRIES:
                raise files.FilesError("size_exceeded")
            path = safe_path(member.name)
            if not (member.isreg() or member.isdir()):
                self.skipped += 1  # links, devices and FIFOs are never created
                continue
            if member.issparse() or (path is not None and path in seen):
                raise _invalid()
            if path is None:
                continue
            seen.add(path)
            if member.isreg():
                content += member.size
                if content > MAX_ARCHIVE_BYTES:
                    raise files.FilesError("size_exceeded")
            first, _, rest = path.partition("/")
            top = first if top is None else top
            if first != top or not (rest or member.isdir()):
                raise files.FilesError("path_invalid")
            if not rest:
                continue
            if protected(rest):
                self.skipped += 1
                continue
            yield from self._member(archive, member, rest)

    def _member(self, archive: tarfile.TarFile, member: tarfile.TarInfo, path: str) -> Iterator[bytes]:
        yield _header(path, member)
        if member.isdir():
            return
        reader = archive.extractfile(member)
        if reader is None:
            raise _invalid()
        prefix = f"blob {member.size}\0".encode("ascii")
        sha256 = self.object_format == "sha256"
        digest = hashlib.sha256(prefix) if sha256 else hashlib.sha1(prefix, usedforsecurity=False)
        left = member.size
        while left:
            try:
                data = reader.read(min(CHUNK, left))
            except (tarfile.TarError, OSError, EOFError):
                raise _invalid() from None
            if not data:
                raise _invalid()
            digest.update(data)
            left -= len(data)
            yield data
        if member.size % tarfile.BLOCKSIZE:
            yield b"\0" * (tarfile.BLOCKSIZE - member.size % tarfile.BLOCKSIZE)
        mode = files.MODE_EXEC if member.mode & 0o100 else files.MODE_FILE
        self.listing.append({"path": path, "blob": digest.hexdigest(), "mode": mode})


def install(
    session: Session,
    directory: str,
    source: BinaryIO,
    object_format: str,
    *,
    guard: files.Guard | None = None,
) -> dict[str, Any]:
    """Import the archive `source` into `directory` of the session's workspace (module docstring); the answer."""
    plain = Repacked(source, object_format)

    def checked(target: str, tree: int) -> AbstractContextManager[object]:
        # the import read the end of a tar: only an archive read to its end without a refusal is moved into place
        if plain.error is not None:
            raise plain.error
        if not plain.finished:
            raise _invalid()
        return nullcontext() if guard is None else guard(target, tree)

    try:
        done = files.import_tar(session, directory, plain, replace=True, guard=checked)
    except files.FilesError:
        if plain.error is not None:
            raise plain.error from None
        raise
    return {**done, "skipped": plain.skipped, "listing": plain.listing}


def fetch(
    session: Session, directory: str, url: str, object_format: str, *, guard: files.Guard | None = None
) -> dict[str, Any]:
    """Download the archive behind `url` and import it into `directory` (module docstring); the answer."""
    if not link_ok(url):
        raise files.FilesError("request_invalid", cause="link_refused")
    files.segments(directory)  # a directory the import refuses is refused before the download
    stage = files.make_stage(session)
    try:
        path = os.path.join(stage, ARCHIVE)
        with open(path, "xb") as out:
            download(url, out)
        with open(path, "rb") as source:
            return install(session, directory, source, object_format, guard=guard)
    finally:
        files.remove_stage(stage)
