"""Only what git does not hold goes into a checkpoint (HOT-37, ADR-111 section 1).

A context archive (ADR-072 section 2) holds the whole workspace. For every repository directory whose commit the
runner knows (`agent_runner.contexts.gittree.Base`: the newest pushed commit of the directory with the blob of every
path) `reduce` writes the archive again without

- every regular file whose content is that commit's blob of its path (and that is not executable: a checkout imports
  files without the executable bit, so a changed mode is a change), and
- every untracked directory of the fixed list `REBUILDABLE` (dependencies and caches that installing or running the
  tools builds again: `node_modules`, `.venv`, `__pycache__`, ...) with everything below it - only when git tracks no
  file below it.

Whatever the bases, `reduce` also leaves out `HISTORY` (`transcript/file-history/`, everything below it): Claude
Code's copies of the files its agent edited, for its own rewind (ADR-072 addendum 2026-12-08). The guest no longer
exports them; an older guest still does, and its archives lose them here, so the saving does not wait for the guest of
every VM to be replaced. It leaves out the bundles of `github.bundle` as well (`bundles/<owner>/<name>/git.bundle`,
`bundle_dir`): GitHub holds their commits (rule E-67), and one bundle of a large repository is above the 32 MiB of a
checkpoint on its own. Their directories stay, so a restore names each one to fetch again (`archive.Context.bundles`).

The archive of a guest of an older golden (without `CHECKPOINT-EXCLUDE`) still holds pictures; with the hub's rule
(`exclude`, `contexts.exclude` of the desired state, ADR-072 addendum 2026-12-12) `reduce` leaves out what the rule
names below `work/` (the screenshot directories and the picture downloads; such a guest recorded no files of the
screenshot tools) and replaces every picture of the lines of a conversation file (`transcript/**.jsonl`) by the
rule's placeholder (`agent_guest.transcript.without_pictures`), as the guest of this release does at its export. The
runner applies the hub's rule only; the checkpoint waits without it (`checkpoint`).

Everything else stays, also what a `.gitignore` ignores (`.env`, notes, build output a session made on purpose): git
does not hold it. `git.json` is the archive's second member: `{"v": 1, "repos": [{"dir", "repo", "commit", "branch",
"files", "deleted", "dropped"}]}` - the reference (repository, branch, commit), the commit's `{path: blob}`, the paths
of the commit the workspace no longer has and the rebuildable directories left out. What stays in the archive is
exactly what git does not hold: the changed and the new files (the committed but unpushed files too - GitHub holds
those commits, but no branch names them, so the archive carries their content like a bundle of them would), with the
transcript.

`expand` is the inverse on the restoring device: the archive's files, and for every repository the commit's files
that the archive does not hold and the workspace had not deleted. Their content comes from `Blobs`: the files a
checkpoint left out are kept on the device, encrypted with a key of the runner's storage key (the plaintext rule of
ADR-072 section 3: no plaintext at rest), content-addressed by blob SHA and bounded like the checkpoint cache. Every
blob a repository needs is read and checked before the copy, under the store's shared lock (`Blobs.in_use`; `evict`
removes nothing while it is held). A repository with a blob the device does not hold or cannot read (a restore on
another device, an evicted or damaged copy) is not guessed: its changes are put below `restore-pending/<dir>/` (and
its deleted paths into `restore-pending/<dir>.deleted`), and the restore names the commit to check out
(`Expanded.pending`). A missing blob never fails the whole restore. The rebuildable directories left out are named
(`Expanded.dropped`).

Both functions are synchronous and read the archive more than once; the caller runs them in a worker thread.
`Reduction` carries the measurement of a checkpoint: what the workspace held and what was stored.
"""

from __future__ import annotations

import contextlib
import fcntl
import io
import json
import os
import tarfile
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, BinaryIO, cast

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_guest.contexts import Exclude, exclude_of
from agent_guest.transcript import without_pictures
from agent_runner import sealfile
from agent_runner.contexts.gittree import Base
from agent_runner.crypto.kdf import hkdf
from agent_runner.github import gitobj, tarsafe

GIT_JSON = "git.json"
GIT_JSON_MAX = 32 * 1024 * 1024
CONTEXT_JSON = "context.json"
WORK = "work"
PENDING = "restore-pending"
TRANSCRIPT = "transcript"
HISTORY = "transcript/file-history"
"""The archive path of Claude Code's file history (module docstring): never stored in a checkpoint."""
BUNDLES = "bundles"
"""The workspace directory of `github.bundle` (`bundles/<owner>/<name>/git.bundle`, module docstring)."""
BUNDLE_FILE = "git.bundle"


def bundle_dir(path: str) -> str | None:
    """`bundles/<owner>/<name>` of the archive path of a bundle `github.bundle` wrote, else None."""
    parts = path.split("/")
    if len(parts) == 5 and parts[:2] == [WORK, BUNDLES] and parts[4] == BUNDLE_FILE:
        return "/".join(parts[1:4])
    return None


REBUILDABLE = frozenset(
    {"node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox"}
)
"""Directory names whose content installing or running the tools builds again (left out unless git tracks below)."""
LOCK = ".lock"
PIECE = 1024 * 1024
NONCE = 12
TAG = 16
BLOB_KEY_INFO = b"agent-runner\0context-blobs"
_SHA_RE = gitobj.OID_RE
"""A blob or commit ID of a SHA-1 or a SHA-256 repository; a blob is hashed in the format its ID has."""


class BlobMissing(Exception):
    """A blob the store does not hold (or one that does not open)."""


def blob_key(storage_key: bytes) -> bytes:
    """The key of the blob store, derived from the runner's storage key."""
    return hkdf(storage_key, BLOB_KEY_INFO)


class Blobs:
    """Content-addressed, encrypted copies of git blobs on the runner host (module docstring).

    `<root>/<sha[:2]>/<sha>`: the content in pieces of `PIECE` bytes, each `nonce ‖ AES-256-GCM(piece)` with the AAD
    `sha ‖ size ‖ index`; written to a temporary name and renamed (0600 in 0700 directories). Reading checks the blob
    SHA of the whole content. `evict` removes the least recently used blobs while the store is over `limit`, and
    nothing while a reader holds `in_use`."""

    def __init__(self, root: Path, key: bytes, limit: int) -> None:
        self.root = root
        self.limit = limit
        self.key = key  # a worker process opens the same store (`offload`, HOT-40)
        self._aead = AESGCM(key)

    def path(self, sha: str) -> Path:
        if not _SHA_RE.fullmatch(sha):
            raise ValueError("blob sha")
        return self.root / sha[:2] / sha

    def _lock(self) -> IO[bytes]:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return (self.root / LOCK).open("a+b")

    @contextlib.contextmanager
    def in_use(self) -> Iterator[None]:
        """The shared lock of the store: `evict` removes nothing while it is held."""
        with self._lock() as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            yield

    def has(self, sha: str) -> bool:
        """Whether the blob is stored; a stored one counts as used now (`evict`)."""
        path = self.path(sha)
        try:
            os.utime(path)
        except OSError:
            return False
        return True

    @staticmethod
    def _aad(sha: str, size: int, index: int) -> bytes:
        return f"{sha}\0{size}\0{index}".encode()

    def put(self, sha: str, reader: IO[bytes], size: int) -> None:
        """Store exactly `size` bytes of `reader` as blob `sha` (refused when the content is another blob)."""
        target = self.path(sha)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        digest = gitobj.hasher(gitobj.object_format(sha))
        digest.update(f"blob {size}\0".encode("ascii"))
        fd, temporary = tempfile.mkstemp(prefix=".blob-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as out:
                left, index = size, 0
                while True:
                    piece = _read(reader, min(PIECE, left))
                    digest.update(piece)
                    nonce = os.urandom(NONCE)
                    out.write(nonce + self._aead.encrypt(nonce, piece, self._aad(sha, size, index)))
                    left -= len(piece)
                    index += 1
                    if not left:
                        break
            if digest.hexdigest() != sha:
                raise ValueError("blob content")
            os.replace(temporary, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
            raise

    def pieces(self, sha: str, size: int) -> Iterator[bytes]:
        """The content of a stored blob of `size` bytes in pieces; `BlobMissing` when it is missing or broken."""
        digest = gitobj.hasher(gitobj.object_format(sha))
        digest.update(f"blob {size}\0".encode("ascii"))
        try:
            with self.path(sha).open("rb") as source:
                left, index = size, 0
                while True:
                    want = min(PIECE, left)
                    sealed = source.read(NONCE + want + TAG)
                    if len(sealed) != NONCE + want + TAG:
                        raise BlobMissing(sha)
                    piece = self._aead.decrypt(sealed[:NONCE], sealed[NONCE:], self._aad(sha, size, index))
                    digest.update(piece)
                    yield piece
                    left -= want
                    index += 1
                    if not left:
                        break
                if source.read(1):
                    raise BlobMissing(sha)
        except (OSError, ValueError, InvalidTag) as failed:
            raise BlobMissing(sha) from failed
        if digest.hexdigest() != sha:
            raise BlobMissing(sha)

    def size(self, sha: str) -> int | None:
        """The content size of a stored blob, None when it is missing."""
        try:
            sealed = self.path(sha).stat().st_size
        except OSError:
            return None
        pieces = max(1, -(-max(0, sealed - NONCE - TAG) // (PIECE + NONCE + TAG)))
        return sealed - pieces * (NONCE + TAG)

    def verify(self, sha: str) -> bool:
        """Whether the blob is stored and reads back as its SHA; a readable one counts as used now (`evict`)."""
        size = self.size(sha)
        if size is None:
            return False
        try:
            for _piece in self.pieces(sha, size):
                pass
        except BlobMissing:
            return False
        return self.has(sha)

    def evict(self) -> int:
        """Remove the least recently used blobs while the store is larger than `limit`; how many were removed.
        Nothing is removed while a reader holds `in_use`."""
        if not self.root.is_dir():
            return 0
        with self._lock() as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            return self._evict()

    def _evict(self) -> int:
        found: list[tuple[float, int, Path]] = []
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue  # the lock file
            for path in folder.iterdir():
                with contextlib.suppress(OSError):
                    status = path.stat()
                    found.append((status.st_mtime, status.st_size, path))
        total = sum(size for _time, size, _path in found)
        removed = 0
        for _time, size, path in sorted(found):
            if total <= self.limit:
                break
            with contextlib.suppress(OSError):
                path.unlink()
                total -= size
                removed += 1
        return removed


def _read(reader: IO[bytes], size: int) -> bytes:
    parts: list[bytes] = []
    if size:
        tarsafe.copy_exact(reader, size, parts.append)
    return b"".join(parts)


# --- reduce -----------------------------------------------------------------------------------------------------------


@dataclass
class Reduction:
    """What a checkpoint's workspace held and what the archive keeps of it (bytes of file content)."""

    workspace_files: int = 0
    workspace_bytes: int = 0
    stored_files: int = 0
    stored_bytes: int = 0
    git_files: int = 0
    git_bytes: int = 0
    rebuildable_files: int = 0
    rebuildable_bytes: int = 0
    repos: int = 0
    history_files: int = 0
    history_bytes: int = 0
    bundle_files: int = 0
    bundle_bytes: int = 0
    picture_files: int = 0
    """Files of an older guest's archive the hub's rule left out (`exclude`, module docstring)."""
    picture_bytes: int = 0

    def line(self) -> str:
        return (
            f"workspace_bytes={self.workspace_bytes} stored_bytes={self.stored_bytes} git_files={self.git_files}"
            f" git_bytes={self.git_bytes} rebuildable_files={self.rebuildable_files}"
            f" rebuildable_bytes={self.rebuildable_bytes} repos={self.repos}"
            f" history_files={self.history_files} history_bytes={self.history_bytes}"
            f" bundle_files={self.bundle_files} bundle_bytes={self.bundle_bytes}"
            + (f" picture_files={self.picture_files} picture_bytes={self.picture_bytes}" if self.picture_files else "")
        )


@dataclass
class _Plan:
    git: dict[str, str] = field(default_factory=dict)
    """Archive path -> blob of the files git holds."""
    drop: set[str] = field(default_factory=set)
    """Archive paths in rebuildable directories (`REBUILDABLE`) and of the file history (`HISTORY`)."""
    repos: list[dict[str, Any]] = field(default_factory=list)


def _owner(path: str, directories: Iterable[str]) -> tuple[str, str] | None:
    """`(dir, rel)` of the repository directory that holds the archive path `work/<dir>/<rel>`."""
    if not path.startswith(f"{WORK}/"):
        return None
    inner = path[len(WORK) + 1 :]
    for directory in directories:
        if inner.startswith(directory + "/"):
            return directory, inner[len(directory) + 1 :]
    return None


@dataclass
class _Scan:
    """What the first pass found in one repository directory."""

    present: bool = False
    seen: set[str] = field(default_factory=set)
    untracked: list[tuple[str, str, bool, int]] = field(default_factory=list)
    """`(archive path, path in the repository, is a directory, size)` of the entries git does not track."""


def _scan(
    entry: tarsafe.Entry,
    bases: Mapping[str, Base],
    scans: dict[str, _Scan],
    plan: _Plan,
    counts: Reduction,
    *,
    rule: Exclude | None = None,
) -> None:
    """One member of the first pass."""
    if entry.path.startswith(f"{WORK}/") and entry.kind == "file":
        counts.workspace_files += 1
        counts.workspace_bytes += entry.size
    if rule is not None and entry.path.startswith(f"{WORK}/") and rule.picture_path(entry.path[len(WORK) + 1 :]):
        plan.drop.add(entry.path)  # an older guest's picture the hub's rule leaves out (module docstring)
        if entry.kind == "file":
            counts.picture_files += 1
            counts.picture_bytes += entry.size
        return
    if entry.path == HISTORY or entry.path.startswith(f"{HISTORY}/"):
        plan.drop.add(entry.path)
        if entry.kind == "file":
            counts.history_files += 1
            counts.history_bytes += entry.size
        return
    if entry.kind == "file" and bundle_dir(entry.path) is not None:
        plan.drop.add(entry.path)
        counts.bundle_files += 1
        counts.bundle_bytes += entry.size
        return
    owned = _owner(entry.path, bases)
    if owned is None:
        for directory, scan in scans.items():
            scan.present = scan.present or entry.path == f"{WORK}/{directory}"
        return
    directory, rel = owned
    base, scan = bases[directory], scans[directory]
    scan.present = True
    if entry.kind == "dir":
        scan.untracked.append((entry.path, rel, True, 0))
        return
    if entry.kind == "file":
        scan.seen.add(rel)
        blob = gitobj.blob_sha_stream(cast(BinaryIO, entry.reader), entry.size, fmt=gitobj.object_format(base.commit))
        if base.files.get(rel) == blob and not entry.mode & 0o111:
            plan.git[entry.path] = blob
            counts.git_files += 1
            counts.git_bytes += entry.size
            return
    if rel not in base.files:
        scan.untracked.append((entry.path, rel, False, entry.size))


def _rebuildable(rel: str, is_dir: bool, tracked_dirs: set[str]) -> str | None:
    """The outermost directory of `REBUILDABLE` that holds `rel` (or is it) and below which git tracks nothing."""
    parts = rel.split("/")
    for depth in range(1, len(parts) + (1 if is_dir else 0)):
        folder = "/".join(parts[:depth])
        if parts[depth - 1] in REBUILDABLE and folder not in tracked_dirs:
            return folder
    return None


def _decide(base: Base, scan: _Scan, plan: _Plan, counts: Reduction) -> dict[str, Any]:
    """Leave out the rebuildable directories of one repository; its `git.json` entry."""
    tracked_dirs = {"/".join(path.split("/")[:depth]) for path in base.files for depth in range(1, path.count("/") + 1)}
    dropped: set[str] = set()
    for path, rel, is_dir, size in scan.untracked:
        folder = _rebuildable(rel, is_dir, tracked_dirs)
        if folder is None:
            continue
        dropped.add(folder)
        plan.drop.add(path)
        if not is_dir:
            counts.rebuildable_files += 1
            counts.rebuildable_bytes += size
    return {
        "dir": base.dir,
        "repo": base.repo,
        "commit": base.commit,
        "branch": base.branch,
        "files": dict(sorted(base.files.items())),
        "deleted": sorted(set(base.files) - scan.seen),
        "dropped": sorted(dropped),
    }


def _plan(
    source: BinaryIO, bases: Mapping[str, Base], limits: tarsafe.Limits, counts: Reduction, rule: Exclude | None
) -> _Plan:
    plan = _Plan()
    scans = {directory: _Scan() for directory in bases}
    for entry in tarsafe.entries(source, limits=limits, links="symlinks"):
        _scan(entry, bases, scans, plan, counts, rule=rule)
    plan.repos = [_decide(bases[directory], scan, plan, counts) for directory, scan in scans.items() if scan.present]
    counts.repos = len(plan.repos)
    return plan


def _member(entry: tarsafe.Entry, path: str | None = None) -> tarfile.TarInfo:
    info = tarfile.TarInfo(path or entry.path)
    info.mode = entry.mode
    info.mtime = 0
    if entry.kind == "dir":
        info.type = tarfile.DIRTYPE
    elif entry.kind == "symlink":
        info.type = tarfile.SYMTYPE
        info.linkname = entry.target or ""
    else:
        info.size = entry.size
    return info


def _git_member(repos: list[dict[str, Any]]) -> tuple[tarfile.TarInfo, bytes]:
    data = json.dumps({"v": 1, "repos": repos}, separators=(",", ":"), sort_keys=True).encode()
    info = tarfile.TarInfo(GIT_JSON)
    info.size, info.mode, info.mtime = len(data), 0o600, 0
    return info, data


def reduce(
    source: Path,
    target: Path,
    bases: Sequence[Base],
    blobs: Blobs,
    limits: tarsafe.Limits,
    *,
    exclude: Mapping[str, Any] | None = None,
) -> Reduction:
    """Write the archive `source` without what git holds to `target` (module docstring); the measurement. `exclude`
    (the hub's rule, for the archive of an older guest) leaves out its pictures as the guest of this release does."""
    by_dir = {base.dir: base for base in bases}
    counts = Reduction()
    rule = None if exclude is None else exclude_of(dict(exclude))
    with sealfile.open_read(source) as first:
        plan = _plan(first, by_dir, limits, counts, rule)
    with (
        blobs.in_use(),
        sealfile.open_read(source) as second,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        for index, entry in enumerate(tarsafe.entries(second, limits=limits, links="symlinks")):
            if index == 1 and plan.repos:
                info, data = _git_member(plan.repos)
                written.addfile(info, io.BytesIO(data))
            blob = plan.git.get(entry.path)
            if blob is not None:
                assert entry.reader is not None
                if not blobs.has(blob):
                    blobs.put(blob, entry.reader, entry.size)
                continue
            if entry.path in plan.drop:
                continue
            if entry.kind == "file" and entry.path.startswith(f"{WORK}/"):
                counts.stored_files += 1
                counts.stored_bytes += entry.size
            if entry.kind == "file" and rule is not None and _conversation(entry.path):
                assert entry.reader is not None
                _add_conversation(written, entry, target, rule.image_placeholder)
            elif entry.kind == "file":
                assert entry.reader is not None
                written.addfile(_member(entry), _Exact(entry.reader, entry.size))
            else:
                written.addfile(_member(entry))
    return counts


def _conversation(path: str) -> bool:
    """A conversation file of the archive's transcript (`transcript/**.jsonl`)."""
    return path.startswith(f"{TRANSCRIPT}/") and path.endswith(".jsonl")


def _add_conversation(written: tarfile.TarFile, entry: tarsafe.Entry, target: Path, placeholder: str) -> None:
    """The conversation member `entry` with every picture of its lines replaced by `placeholder`
    (`agent_guest.transcript.without_pictures`, the hub's rule); staged sealed beside `target` (no plaintext at
    rest)."""
    assert entry.reader is not None
    staged = target.with_name(target.name + ".conversation")
    size, carry = 0, b""
    try:
        with sealfile.open_write(staged) as out:
            reader = _Exact(entry.reader, entry.size)
            while data := reader.read(PIECE):
                *lines, carry = (carry + data).split(b"\n")
                for line in lines:
                    cleaned = without_pictures(line + b"\n", placeholder)
                    out.write(cleaned)
                    size += len(cleaned)
            out.write(carry)  # an incomplete last line as it is (the guest exports complete lines only)
            size += len(carry)
        info = _member(entry)
        info.size = size
        with sealfile.open_read(staged) as back:
            written.addfile(info, _Exact(back, size))
    finally:
        staged.unlink(missing_ok=True)


class _Exact:
    def __init__(self, reader: IO[bytes], size: int) -> None:
        self._reader, self._left = reader, size

    def read(self, size: int = -1) -> bytes:
        want = self._left if size < 0 else min(size, self._left)
        data = _read(self._reader, want)
        self._left -= len(data)
        return data


# --- expand -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Pending:
    """A repository whose committed files the device does not hold: check out `commit` of `repo` into `dir`."""

    dir: str
    repo: str
    commit: str
    branch: str | None


@dataclass
class Expanded:
    """What `expand` restored: the bases now complete in the workspace, the repositories left pending and the
    rebuildable directories the checkpoint left out (workspace paths)."""

    bases: list[Base] = field(default_factory=list)
    pending: list[Pending] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    git_files: int = 0


def _paths(found: Any) -> bool:
    return isinstance(found, list) and all(isinstance(path, str) and tarsafe.safe_path(path) == path for path in found)


def parse_git(raw: bytes) -> list[dict[str, Any]]:
    """The repositories of a `git.json` (exact keys, plain relative paths, blob SHAs); `ValueError` otherwise."""
    data: Any = json.loads(raw.decode("utf-8"))
    if (
        not isinstance(data, dict)
        or set(data) != {"v", "repos"}
        or data["v"] != 1
        or not isinstance(data["repos"], list)
    ):
        raise ValueError("git.json")
    keys = {"dir", "repo", "commit", "branch", "files", "deleted", "dropped"}
    for repo in data["repos"]:
        if not isinstance(repo, dict) or set(repo) != keys:
            raise ValueError("git.json")
        directory, files, deleted = repo["dir"], repo["files"], repo["deleted"]
        if not isinstance(directory, str) or tarsafe.safe_path(directory) != directory or directory.startswith(PENDING):
            raise ValueError("git.json")
        if (
            not isinstance(repo["repo"], str)
            or not isinstance(repo["commit"], str)
            or not _SHA_RE.fullmatch(repo["commit"])
        ):
            raise ValueError("git.json")
        if repo["branch"] is not None and not isinstance(repo["branch"], str):
            raise ValueError("git.json")
        if not isinstance(files, dict) or not _paths(deleted) or not _paths(repo["dropped"]):
            raise ValueError("git.json")
        for path, sha in files.items():
            if tarsafe.safe_path(path) != path or tarsafe.protected(path) or not isinstance(sha, str):
                raise ValueError("git.json")
            if not _SHA_RE.fullmatch(sha):
                raise ValueError("git.json")
        if not all(path in files for path in deleted):
            raise ValueError("git.json")
    return list(data["repos"])


def read_git(source: BinaryIO, limits: tarsafe.Limits) -> list[dict[str, Any]] | None:
    """The repositories of the archive's `git.json` (its second member), None for an archive without one."""
    entries = tarsafe.entries(source, limits=limits, links="symlinks")
    next(entries, None)
    entry = next(entries, None)
    if entry is None or entry.path != GIT_JSON or entry.reader is None or entry.size > GIT_JSON_MAX:
        return None
    return parse_git(_read(entry.reader, entry.size))


class _Writer:
    """Members of the expanded archive, every parent directory written before its first child."""

    def __init__(self, out: tarfile.TarFile) -> None:
        self.out = out
        self.dirs: set[str] = set()

    def parents(self, path: str) -> None:
        parts = path.split("/")
        for depth in range(1, len(parts)):
            folder = "/".join(parts[:depth])
            if folder not in self.dirs:
                info = tarfile.TarInfo(folder)
                info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, 0
                self.out.addfile(info)
                self.dirs.add(folder)

    def add(self, info: tarfile.TarInfo, reader: Any = None) -> None:
        if info.isdir():
            if info.name in self.dirs:
                return
            self.dirs.add(info.name)
        self.parents(info.name)
        self.out.addfile(info, reader)


def _pieces_reader(pieces: Iterator[bytes]) -> Any:
    """A reader of exactly the blob's bytes for `tarfile` (which reads exactly the member's size; `Blobs.pieces`
    yields exactly that many or raises `BlobMissing`)."""

    class _Reader:
        buffer = b""

        def read(self, size: int) -> bytes:
            while len(self.buffer) < size:
                self.buffer += next(pieces)
            data, self.buffer = self.buffer[:size], self.buffer[size:]
            return data

    return _Reader()


class _Unreadable(Exception):
    """A blob of the repository `directory` broke after its check."""

    def __init__(self, directory: str) -> None:
        super().__init__(directory)
        self.directory = directory


def expand(source: Path, target: Path, blobs: Blobs, limits: tarsafe.Limits) -> Expanded | None:
    """Write the full archive of a reduced one to `target` (module docstring); None for an archive without `git.json`
    (it is complete as it is). A repository with a blob that is missing or does not read back is left pending."""
    with sealfile.open_read(source) as first:
        repos = read_git(first, limits)
    if repos is None:
        return None
    held = _held(source, limits, [repo["dir"] for repo in repos])
    with blobs.in_use():
        waiting: set[str] = set()
        for repo in repos:
            # only the files the archive left out come from the blobs: not deleted and not held (changed) in it
            skip = set(repo["deleted"]) | held[repo["dir"]]
            if not all(blobs.verify(sha) for path, sha in repo["files"].items() if path not in skip):
                waiting.add(repo["dir"])
        while True:
            try:
                return _expand(source, target, repos, blobs, limits=limits, waiting=waiting)
            except _Unreadable as broken:  # damaged after its check: that repository waits as well
                waiting.add(broken.directory)


def _expand(
    source: Path, target: Path, repos: list[dict[str, Any]], blobs: Blobs, *, limits: tarsafe.Limits, waiting: set[str]
) -> Expanded:
    pending = [Pending(repo["dir"], repo["repo"], repo["commit"], repo["branch"]) for repo in repos]
    result = Expanded(
        pending=[item for item in pending if item.dir in waiting],
        dropped=[f"{repo['dir']}/{path}" for repo in repos for path in repo["dropped"]],
    )
    complete = {repo["dir"]: repo for repo in repos if repo["dir"] not in waiting}
    with (
        sealfile.open_read(source) as second,
        sealfile.open_write(target) as out,
        tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as written,
    ):
        writer = _Writer(written)
        present = _copy(second, writer, limits, pending=waiting, complete=set(complete))
        for directory, repo in complete.items():
            result.git_files += _committed(writer, blobs, repo, present[directory])
            result.bases.append(Base(directory, repo["repo"], repo["commit"], repo["branch"], dict(repo["files"])))
        for repo in repos:
            if repo["dir"] in waiting and repo["deleted"]:
                data = "".join(f"{path}\n" for path in repo["deleted"]).encode()
                info = tarfile.TarInfo(f"{WORK}/{PENDING}/{repo['dir']}.deleted")
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                writer.add(info, io.BytesIO(data))
    return result


def _held(source: Path, limits: tarsafe.Limits, directories: Sequence[str]) -> dict[str, set[str]]:
    """The paths (in the repository) of the non-directory members the archive holds in each repository directory."""
    found: dict[str, set[str]] = {directory: set() for directory in directories}
    with sealfile.open_read(source) as handle:
        for entry in tarsafe.entries(handle, limits=limits, links="symlinks"):
            owned = None if entry.kind == "dir" else _owner(entry.path, directories)
            if owned is not None:
                found[owned[0]].add(owned[1])
    return found


def _moved(path: str, pending: set[str]) -> str:
    """The path of a member of a pending repository below `restore-pending/`, any other path as it is."""
    for directory in pending:
        prefix = f"{WORK}/{directory}"
        if path == prefix or path.startswith(prefix + "/"):
            return f"{WORK}/{PENDING}/{directory}{path[len(prefix) :]}"
    return path


def _copy(
    source: BinaryIO, writer: _Writer, limits: tarsafe.Limits, *, pending: set[str], complete: set[str]
) -> dict[str, set[str]]:
    """Copy the archive's members (without `git.json`); the paths it holds of every complete repository."""
    present: dict[str, set[str]] = {directory: set() for directory in complete}
    for index, entry in enumerate(tarsafe.entries(source, limits=limits, links="symlinks")):
        if index == 1 and entry.path == GIT_JSON:
            continue
        path = _moved(entry.path, pending)
        owned = None if entry.kind == "dir" else _owner(path, complete)
        if owned is not None:
            present[owned[0]].add(owned[1])
        reader = _Exact(entry.reader, entry.size) if entry.kind == "file" and entry.reader is not None else None
        writer.add(_member(entry, path), reader)
    return present


def _committed(writer: _Writer, blobs: Blobs, repo: Mapping[str, Any], present: set[str]) -> int:
    """Add the committed files of a repository the archive left out; how many (`_Unreadable` for a broken blob)."""
    deleted, added = set(repo["deleted"]), 0
    for rel, sha in sorted(repo["files"].items()):
        if rel in deleted or rel in present:
            continue
        size = blobs.size(sha)
        info = tarfile.TarInfo(f"{WORK}/{repo['dir']}/{rel}")
        info.size, info.mode, info.mtime = size or 0, 0o644, 0
        try:
            if size is None:
                raise BlobMissing(sha)
            writer.add(info, _pieces_reader(blobs.pieces(sha, size)))
        except BlobMissing:
            raise _Unreadable(repo["dir"]) from None
        added += 1
    return added
