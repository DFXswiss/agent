"""A repository archive fetched by the session VM itself (03-api.md section 7.1 ``files/fetch``, guest change
``GUEST-FILES-FETCH``; ADR-2020 package ML-06, the hand-over of ML-20's ``ci.github.archive_url``, 16-ci-runners.md).
Standard library only.

The runner resolves the ref of a ``github.checkout`` to its commit, asks GitHub for the commit's tarball without
following the redirect and hands the control process only that short-lived link of GitHub's codeload host, which carries
its own grant for that one archive. No credential of the runner enters the VM, and the repository's bytes no longer
pass through the runner's event loop (``agent_runner.github.checkout``).

* ``link_ok(url)``: ``https``, exactly the host ``CODELOAD`` (no port, no user info), printable ASCII without a
  backslash, at most ``URL_MAX`` characters; anything else is ``request_invalid`` with the cause ``link_refused``
  before anything is fetched.
* One deadline bounds the whole request (``Deadline``, ``DEADLINE_S``): the connection, the first answer, the download,
  the repack, the import and the scanner's survey. Every connect and read waits at most what is left of it (and at most
  ``READ_TIMEOUT_S``), the repack checks it before each piece, and it is checked once more inside the scanner's guard
  right before the move into place: after its end nothing moves (``unavailable`` with ``fetch_failed``). After that last
  check only the rename, the scanner's record of its finished survey and the write of the answer serialized before it
  remain, so the request ends below the runner's read timeout of the call (``guestlink.client.FILES_TIMEOUT_S``,
  600 s) with ``DEADLINE_S`` 540 s.
* ``download(url, out)``: one ``GET`` with ``http.client``, which reads no proxy of the environment and follows no
  redirect: an answer other than ``200`` is ``unavailable`` with the cause ``fetch_refused``; a failed connection, TLS
  handshake or read, an answer shorter than its ``Content-Length`` (``read1`` returns an early end without
  ``IncompleteRead``), the end of the deadline, or a file of the staging directory that cannot be written (a full
  disk) is ``unavailable`` with the cause ``fetch_failed``. At most ``MAX_ARCHIVE_BYTES`` (512 MiB,
  ``size_exceeded``), written to a file of a staging directory inside the root-owned session directory
  (``files.make_stage``), which the session can neither list nor read.
* ``install(session, dir, archive, object_format, guard=)``: the archive is read as an untrusted gzip tar and
  rewritten as a plain tar on the fly (``Repacked``), with the rules of the runner's ``tarsafe.repack``: one top
  directory shared by every member, which is stripped (``path_invalid`` otherwise); absolute, ``..``, empty and ``.git``
  segments, control characters and backslashes are ``path_invalid``; links, devices and FIFOs are skipped and counted,
  and so is every member with a protected name (``files.PROTECTED``, the instruction and configuration files of the
  session's program); a sparse member or the same path twice is ``request_invalid`` with the cause ``archive_invalid``,
  and so is an archive that is no gzip tar or ends early: the gzip stream must end with its trailer (CRC-32 and length,
  checked by ``zlib``) and nothing after it, and the tar with its end blocks (``Gunzipped.finish``), since a stream cut
  at a member boundary otherwise reads as a clean end; more than ``files.MAX_ENTRIES`` members, more than
  ``MAX_ARCHIVE_BYTES`` of content or of plain tar, or an extended header over ``files.MAX_HEADER`` is
  ``size_exceeded``. Files become ``0600``, ``0700`` where the owner may execute them (git's ``100755``, HOT-62),
  directories ``0700``. The plain tar goes straight into ``files.import_tar`` (``replace=true``, the workspace scanner's
  ``guard``, one rename), so nothing of it is written twice; the move into place happens only after the whole archive
  was read without a refusal, its answer is serialized and within ``ANSWER_MAX_BYTES``, and the deadline holds.
* The answer is ``{files, bytes, skipped, listing}``, serialized as ``routing.json_response`` writes it: the counts of
  the import, the members left out, and per file its path below ``dir``, its git blob in ``object_format`` (``sha1`` or
  ``sha256``, the format of the commit's ID) and git's mode, which the runner records as the workspace's base
  (``merge_prep``, ``gittree``) without reading the files again. An answer over ``ANSWER_MAX_BYTES`` (the bound of the
  runner, ``guestlink.client.FETCH_ANSWER_MAX_BYTES``: many files with long paths) is ``unavailable`` with the cause
  ``answer_too_large`` before anything moves, and the runner takes the checkout its own way.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import socket
import ssl
import tarfile
import time
import zlib
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from typing import IO, BinaryIO, cast
from urllib.parse import urlsplit

from agent_guest import files
from agent_guest.state import Session

CODELOAD = "codeload.github.com"
"""The only host a link may name: GitHub's archive host, whose links carry their own grant for one archive."""
HTTPS_PORT = 443
URL_MAX = 4096
MAX_ARCHIVE_BYTES = files.MAX_IMPORT_BYTES
"""The bound of the downloaded archive, of its content and of the plain tar (512 MiB, as the runner's checkout)."""
ANSWER_MAX_BYTES = 64 * 1024 * 1024
"""The bound of the serialized answer: the runner's `guestlink.client.FETCH_ANSWER_MAX_BYTES`."""
READ_TIMEOUT_S = 60.0
"""The bound of one connect or read of the download (and never longer than what is left of the deadline)."""
DEADLINE_S = 540.0
"""The bound of the whole request up to the move into place (module docstring): 60 s below the runner's 600 s."""
CHUNK = files.CHUNK
USER_AGENT = "agent-guest"
ARCHIVE = "archive.tar.gz"
OBJECT_FORMATS = frozenset({"sha1", "sha256"})
END = b"\0" * (2 * tarfile.BLOCKSIZE)
GZIP_WBITS = 16 + zlib.MAX_WBITS
"""`zlib`'s window bits of exactly one gzip member, whose trailer it checks."""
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


def _failed() -> files.FilesError:
    return files.FilesError("unavailable", cause="fetch_failed")


class Deadline:
    """The one bound of a whole `files/fetch` request (module docstring)."""

    def __init__(self, seconds: float = DEADLINE_S) -> None:
        self.end = time.monotonic() + seconds

    def left(self) -> float:
        """The seconds left; `unavailable` with `fetch_failed` once none are."""
        left = self.end - time.monotonic()
        if left <= 0:
            raise _failed()
        return left

    def wait(self) -> float:
        """How long one connect or read may wait: what is left, at most `READ_TIMEOUT_S`."""
        return min(READ_TIMEOUT_S, self.left())


def _connection(host: str, timeout: float) -> http.client.HTTPConnection:
    """The connection of a download: TLS with the system's trust store, to port 443 of `host`."""
    return http.client.HTTPSConnection(host, HTTPS_PORT, timeout=timeout, context=ssl.create_default_context())


def download(url: str, out: IO[bytes], *, limit: int = MAX_ARCHIVE_BYTES, deadline: Deadline | None = None) -> int:
    """Write the answer of one `GET url` to `out` (module docstring); the number of bytes."""
    clock = Deadline() if deadline is None else deadline
    parts = urlsplit(url)
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    connection = _connection(str(parts.hostname), clock.wait())
    try:
        try:
            connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
            # kept here: an answer that closes the connection takes the socket away from `connection`
            sock: socket.socket = connection.sock
            sock.settimeout(clock.wait())
            response = connection.getresponse()
        except (OSError, http.client.HTTPException):
            raise _failed() from None
        if response.status != 200:
            raise files.FilesError("unavailable", cause="fetch_refused")
        expected = response.length  # the `Content-Length`; None without one or for a chunked answer
        total = _body(sock, response, out, limit, clock)
        if expected is not None and total != expected:
            raise _failed()  # the connection ended before the announced length
        return total
    finally:
        connection.close()


def _body(sock: socket.socket, response: http.client.HTTPResponse, out: IO[bytes], limit: int, clock: Deadline) -> int:
    """Copy the body of `response` to `out`: one socket read per piece (`read1`), each within the deadline."""
    total = 0
    while True:
        try:
            if not response.isclosed():  # a finished answer closed its socket: `read1` then reads nothing
                sock.settimeout(clock.wait())
            chunk = response.read1(CHUNK)
        except (OSError, http.client.HTTPException):
            raise _failed() from None
        if not chunk:
            return total
        total += len(chunk)
        if total > limit:
            raise files.FilesError("size_exceeded")
        try:
            out.write(chunk)
        except OSError:
            raise _failed() from None  # a full disk: the runner takes its own way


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


def encode(answer: object) -> bytes:
    """The answer's body as `routing.json_response` writes it."""
    return json.dumps(answer, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


class Gunzipped:
    """The plain bytes of exactly one gzip member, inflated as `tarfile` reads them (at most `MAX_ARCHIVE_BYTES`); data
    that is no gzip is `archive_invalid`. `finish` checks the two ends a cut stream lacks (module docstring)."""

    def __init__(self, source: BinaryIO) -> None:
        self._source = source
        self._inflate = zlib.decompressobj(wbits=GZIP_WBITS)
        self._input = b""
        self.size = 0
        self._content_end = 0
        """The offset just after the last byte that is not NUL."""

    def read(self, size: int = -1) -> bytes:
        want = CHUNK if size <= 0 else size
        while not self._inflate.eof:
            if not self._input:
                self._input = self._source.read(CHUNK)
                if not self._input:
                    return b""  # the archive ended early: `finish` refuses it
            try:
                data = self._inflate.decompress(self._input, want)
            except zlib.error:
                raise _invalid() from None
            self._input = self._inflate.unconsumed_tail
            if data:
                self._take(data)
                return data
        return b""

    def _take(self, data: bytes) -> None:
        kept = len(data.rstrip(b"\0"))
        if kept:
            self._content_end = self.size + kept
        self.size += len(data)
        if self.size > MAX_ARCHIVE_BYTES:
            raise files.FilesError("size_exceeded")

    def finish(self, end: int) -> None:
        """Refuse the archive (`archive_invalid`) unless the gzip stream ended with its checked trailer and nothing
        after it, and the tar whose last member ends at `end` has its end blocks there: nothing but NUL from `end` on,
        at least two blocks of it."""
        while self.read(CHUNK):
            pass
        if not self._inflate.eof or self._inflate.unused_data or self._source.read(1):
            raise _invalid()
        if self._content_end > end or self.size < end + len(END):
            raise _invalid()


class Repacked:
    """The plain tar of an untrusted gzip tar, produced while it is read (module docstring); a readable stream for
    `files.import_tar`. A refusal is kept in `error` (the import may report it as its own `request_invalid`), and
    `finished` says that the end of the archive was produced after both ends were checked (`Gunzipped.finish`)."""

    def __init__(self, source: BinaryIO, object_format: str, deadline: Deadline | None = None) -> None:
        if object_format not in OBJECT_FORMATS:
            raise files.FilesError("request_invalid")
        self.object_format = object_format
        self.listing: list[dict[str, str]] = []
        self.skipped = 0
        self.produced = 0
        self.content = 0
        """The bytes of the imported files (the answer's `bytes`)."""
        self.listed = 0
        """The bytes the listing's entries take in the answer, each with its separator."""
        self.finished = False
        self.error: files.FilesError | None = None
        self._deadline = Deadline() if deadline is None else deadline
        self._pieces = self._plain(source)
        self._buffer = bytearray()

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self._buffer) < size:
            try:
                piece = self._next()
            except StopIteration:
                break
            except files.FilesError as error:
                self.error = error
                raise
            self._buffer += piece
        cut = len(self._buffer) if size < 0 else min(size, len(self._buffer))
        data = bytes(self._buffer[:cut])
        del self._buffer[:cut]
        return data

    def _next(self) -> bytes:
        """The next piece of the plain tar, within the deadline and `MAX_ARCHIVE_BYTES`."""
        self._deadline.left()
        piece = next(self._pieces)
        self.produced += len(piece)
        if self.produced > MAX_ARCHIVE_BYTES:
            raise files.FilesError("size_exceeded")
        return piece

    def answer(self) -> bytes:
        """The serialized answer (module docstring); `unavailable` with `answer_too_large` over `ANSWER_MAX_BYTES`."""
        counts = {"files": len(self.listing), "bytes": self.content, "skipped": self.skipped}
        body = encode({**counts, "listing": self.listing})
        if len(body) > ANSWER_MAX_BYTES:
            raise _too_large()
        return body

    def _plain(self, source: BinaryIO) -> Iterator[bytes]:
        # A tar error escapes `_members` only from opening or closing the stream: every read inside is turned into
        # `archive_invalid` (or another refusal) where it happens.
        plain = Gunzipped(source)
        try:
            with tarfile.open(fileobj=cast(IO[bytes], plain), mode="r|", tarinfo=files.CappedInfo) as archive:
                yield from self._members(archive)
                plain.finish(archive.offset)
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
        entry = {"path": path, "blob": digest.hexdigest(), "mode": mode}
        self.listing.append(entry)
        self.content += member.size
        self.listed += len(encode(entry)) + 1
        if self.listed > ANSWER_MAX_BYTES:
            raise _too_large()  # early: the whole answer is measured once more before the move (`answer`)


def _too_large() -> files.FilesError:
    return files.FilesError("unavailable", cause="answer_too_large")


@contextmanager
def _in_time(inner: AbstractContextManager[object], deadline: Deadline) -> Iterator[None]:
    """`inner` (the scanner's guard), with the deadline checked once more inside it, right before the move."""
    with inner:
        deadline.left()
        yield


def install(
    session: Session,
    directory: str,
    source: BinaryIO,
    object_format: str,
    *,
    guard: files.Guard | None = None,
    deadline: Deadline | None = None,
) -> bytes:
    """Import the archive `source` into `directory` of the session's workspace (module docstring); the serialized
    answer. Nothing moves into place unless the archive was read to both its ends without a refusal, its answer fits
    `ANSWER_MAX_BYTES` and the deadline holds."""
    clock = Deadline() if deadline is None else deadline
    plain = Repacked(source, object_format, clock)
    answered: list[bytes] = []

    def checked(target: str, tree: int) -> AbstractContextManager[object]:
        # the import read the end of the plain tar: only an archive read to its ends without a refusal moves
        if plain.error is not None:
            raise plain.error
        if not plain.finished:
            raise _invalid()
        answered.append(plain.answer())
        clock.left()
        return _in_time(nullcontext() if guard is None else guard(target, tree), clock)

    try:
        files.import_tar(session, directory, plain, replace=True, guard=checked)
    except files.FilesError:
        if plain.error is not None:
            raise plain.error from None
        raise
    return answered[0]


def fetch(session: Session, directory: str, url: str, object_format: str, *, guard: files.Guard | None = None) -> bytes:
    """Download the archive behind `url` and import it into `directory` (module docstring); the serialized answer.
    The deadline starts here, with the request."""
    deadline = Deadline()
    if not link_ok(url):
        raise files.FilesError("request_invalid", cause="link_refused")
    files.segments(directory)  # a directory the import refuses is refused before the download
    stage = files.make_stage(session)
    try:
        path = os.path.join(stage, ARCHIVE)
        _download_to(url, path, deadline)
        with open(path, "rb") as source:
            return install(session, directory, source, object_format, guard=guard, deadline=deadline)
    finally:
        files.remove_stage(stage)


def _download_to(url: str, path: str, deadline: Deadline) -> None:
    """`download` into the new file `path`; a file that cannot be made, written or closed (a full disk) is
    `unavailable` with `fetch_failed`, after which the runner takes its own way."""
    try:
        with open(path, "xb") as out:
            download(url, out, deadline=deadline)
    except OSError:
        raise _failed() from None
